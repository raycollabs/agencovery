from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol

from agencovery.model import (
    AgencoveryError,
    DispatchContext,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
)
from agencovery.ports.dispatch import CancellationSignal


class ProviderAdapter(Protocol):
    supports_fencing: bool

    def submit(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    def lookup(self, provider_idempotency_key: str) -> ProbeResult: ...


@dataclass
class _ProviderState:
    supports_fencing: bool = True
    idempotency_window_seconds: int = 300
    lock: threading.Lock = field(default_factory=threading.Lock)
    attempts: int = 0
    accepted: int = 0
    duplicate_replays: int = 0
    current_generation: dict[str, int] = field(default_factory=dict)
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)
    accepted_at: dict[str, float] = field(default_factory=dict)
    input_digests: dict[str, str] = field(default_factory=dict)
    expired_keys: set[str] = field(default_factory=set)
    fail_after_accept_keys: set[str] = field(default_factory=set)
    lookup_mode: str = "auto"


class LocalHttpProviderServer:
    # Sample: Start local HTTP provider fixture. POST /v1/effects. GET /v1/effects/<key>.
    def __init__(
        self,
        *,
        supports_fencing: bool = True,
        idempotency_window_seconds: int = 300,
    ) -> None:
        self._state = _ProviderState(
            supports_fencing=supports_fencing,
            idempotency_window_seconds=idempotency_window_seconds,
        )
        state = self._state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                if self.path != "/v1/effects":
                    self._send(404, {"error": "not_found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                run_id = str(payload["runId"])
                generation = int(payload["generation"])
                key = str(payload["providerIdempotencyKey"])
                op_id = str(payload["operationId"])
                in_digest = str(payload["inputIdentityDigest"])
                drop = False
                with state.lock:
                    state.attempts += 1
                    if state.supports_fencing:
                        cur = state.current_generation.get(run_id, generation)
                        if generation < cur:
                            self._send(
                                409,
                                {"code": "STALE_GENERATION", "current": cur},
                            )
                            return
                        state.current_generation[run_id] = cur
                    if key in state.receipts:
                        if state.input_digests[key] != in_digest:
                            self._send(409, {"code": "OPERATION_CONFLICT"})
                            return
                        age = time.monotonic() - state.accepted_at[key]
                        if key in state.expired_keys or age > state.idempotency_window_seconds:
                            self._send(409, {"code": "IDEMPOTENCY_EXPIRED"})
                            return
                        state.duplicate_replays += 1
                        self._send(200, dict(state.receipts[key]))
                        return
                    state.accepted += 1
                    receipt = {
                        "operationId": op_id,
                        "providerIdempotencyKey": key,
                        "status": "accepted",
                    }
                    state.receipts[key] = receipt
                    state.accepted_at[key] = time.monotonic()
                    state.input_digests[key] = in_digest
                    if key in state.fail_after_accept_keys:
                        state.fail_after_accept_keys.discard(key)
                        drop = True
                if drop:
                    self._send(504, {"code": "GATEWAY_TIMEOUT_AFTER_ACCEPT"})
                    return
                self._send(200, dict(receipt))

            def do_GET(self) -> None:
                prefix = "/v1/effects/"
                if not self.path.startswith(prefix):
                    self._send(404, {"error": "not_found"})
                    return
                key = self.path[len(prefix) :]
                with state.lock:
                    if state.lookup_mode == "ambiguous":
                        self._send(200, {"status": "UNKNOWN", "definitive": False})
                        return
                    if state.lookup_mode == "not_found_definitive":
                        self._send(200, {"status": "NOT_FOUND", "definitive": True})
                        return
                    if key in state.expired_keys:
                        self._send(200, {"status": "UNKNOWN", "definitive": False})
                        return
                    found = state.receipts.get(key)
                    if found is not None:
                        self._send(200, {"status": "FOUND", "result": dict(found)})
                        return
                    self._send(200, {"status": "NOT_FOUND", "definitive": False})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}"

    @property
    def attempts(self) -> int:
        with self._state.lock:
            return self._state.attempts

    @property
    def accepted(self) -> int:
        with self._state.lock:
            return self._state.accepted

    @property
    def duplicate_replays(self) -> int:
        with self._state.lock:
            return self._state.duplicate_replays

    def advance_generation(self, run_id: str, generation: int) -> None:
        with self._state.lock:
            self._state.current_generation[run_id] = max(
                self._state.current_generation.get(run_id, 0), generation
            )

    def fail_next_receipt(self, key: str) -> None:
        with self._state.lock:
            self._state.fail_after_accept_keys.add(key)

    def expire_key(self, key: str) -> None:
        with self._state.lock:
            self._state.expired_keys.add(key)

    def set_lookup_mode(self, mode: str) -> None:
        with self._state.lock:
            self._state.lookup_mode = mode

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


class HttpProviderClient:
    def send(
        self, ctx: DispatchContext, request: Mapping[str, Any], cancel: CancellationSignal
    ) -> Mapping[str, Any]:
        cancel.check()
        remaining = cancel.remaining_seconds()
        timeout = self._timeout if remaining is None else min(self._timeout, remaining)
        if timeout <= 0:
            raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, ctx.effect_key)
        return HttpProviderClient(
            self._base_url, supports_fencing=self.supports_fencing, timeout_seconds=timeout
        ).submit(ctx, request)

    # Sample: Send ctx to local HTTP fixture. Map 409 STALE_GENERATION and 504 timeout to errors.
    def __init__(
        self,
        base_url: str,
        *,
        supports_fencing: bool = True,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.supports_fencing = supports_fencing
        self._timeout = timeout_seconds

    def submit(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
    ) -> dict[str, Any]:
        body = json.dumps({**ctx.to_dict(), "request": dict(request)}).encode("utf-8")
        req = urllib.request.Request(  # noqa: S310
            f"{self._base_url}/v1/effects",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # noqa: S310
                data: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
                if (
                    not isinstance(data, dict)
                    or data.get("status") != "accepted"
                    or data.get("providerIdempotencyKey") != ctx.provider_idempotency_key
                    or data.get("operationId") != ctx.operation_id
                ):
                    raise AgencoveryError(ErrorCode.EFFECT_OUTCOME_UNKNOWN, "unverified receipt")
                return data
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
                code = str(parsed.get("code", "")) if isinstance(parsed, dict) else ""
            except ValueError:
                code = ""
            if err.code == 409 and code == "STALE_GENERATION":
                raise AgencoveryError(ErrorCode.STALE_GENERATION, ctx.run_id) from None
            if err.code == 409 and code == "OPERATION_CONFLICT":
                raise AgencoveryError(ErrorCode.OPERATION_CONFLICT, ctx.operation_id) from None
            if err.code in (502, 503, 504) or code == "IDEMPOTENCY_EXPIRED":
                raise TimeoutError(f"http {err.code}") from None
            raise AgencoveryError(ErrorCode.EFFECT_OUTCOME_UNKNOWN, f"http {err.code}") from None

    def lookup(self, provider_idempotency_key: str) -> ProbeResult:
        req = urllib.request.Request(  # noqa: S310
            f"{self._base_url}/v1/effects/{provider_idempotency_key}",
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # noqa: S310
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return ProbeResult(ProbeStatus.UNKNOWN, {"definitive": False})
        if not isinstance(data, dict):
            return ProbeResult(ProbeStatus.UNKNOWN, {})
        status = str(data.get("status", "UNKNOWN"))
        if status == "FOUND":
            result = data.get("result")
            if (
                not isinstance(result, dict)
                or result.get("status") != "accepted"
                or result.get("providerIdempotencyKey") != provider_idempotency_key
            ):
                return ProbeResult(ProbeStatus.UNKNOWN, {})
            return ProbeResult(ProbeStatus.FOUND, dict(result))
        if status == "NOT_FOUND":
            return ProbeResult(
                ProbeStatus.NOT_FOUND, {"definitive": data.get("definitive") is True}
            )
        return ProbeResult(ProbeStatus.UNKNOWN, {"definitive": False})


class HttpProviderReconciler:
    # Sample: Probe HTTP provider by stable key. Return FOUND, NOT_FOUND, or UNKNOWN.
    def __init__(self, client: ProviderAdapter) -> None:
        self._client = client

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        key = str(
            request.get("provider_idempotency_key") or request.get("operation_id") or effect_key
        )
        return self._client.lookup(key)
