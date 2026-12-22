from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agencovery.model import (
    AgencoveryError,
    DispatchContext,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
    digest_of,
)


@dataclass(frozen=True)
class ProviderReceipt:
    operation_id: str
    provider_idempotency_key: str
    input_identity_digest: str
    status: str
    payload: Mapping[str, Any]
    accepted_at: int


@dataclass
class FakeIdempotentProvider:
    # Sample: Submit R31 twice within window. Check accepted == 1 and duplicate_replays == 1.
    supports_fencing: bool = True
    idempotency_window_seconds: int = 300
    clock: Callable[[], int] = lambda: 0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    attempts: int = 0
    accepted: int = 0
    duplicate_replays: int = 0
    current_generation: dict[str, int] = field(default_factory=dict)
    _receipts: dict[str, ProviderReceipt] = field(default_factory=dict)
    _window_expired: set[str] = field(default_factory=set)
    probe_mode: str = "auto"

    def advance_generation(self, run_id: str, generation: int) -> None:
        with self._lock:
            self.current_generation[run_id] = max(
                self.current_generation.get(run_id, 0), generation
            )

    def expire_idempotency_key(self, key: str) -> None:
        with self._lock:
            self._window_expired.add(key)

    def submit(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
        *,
        fail_after_accept: bool = False,
    ) -> ProviderReceipt:
        with self._lock:
            self.attempts += 1
            if self.supports_fencing:
                cur = self.current_generation.get(ctx.run_id, ctx.generation)
                if ctx.generation < cur:
                    raise AgencoveryError(
                        ErrorCode.STALE_GENERATION,
                        f"provider refused stale generation {ctx.generation} < {cur}",
                    )
                self.current_generation[ctx.run_id] = cur

            key = ctx.provider_idempotency_key
            existing = self._receipts.get(key)
            if existing is not None:
                if existing.input_identity_digest != ctx.input_identity_digest:
                    raise AgencoveryError(
                        ErrorCode.OPERATION_CONFLICT,
                        f"conflicting input digest for {key}",
                    )
                if (
                    key in self._window_expired
                    or self.clock() - existing.accepted_at > self.idempotency_window_seconds
                ):
                    raise AgencoveryError(
                        ErrorCode.EFFECT_OUTCOME_UNKNOWN,
                        f"idempotency window expired for {key}",
                    )
                self.duplicate_replays += 1
                receipt = existing
            else:
                self.accepted += 1
                receipt = ProviderReceipt(
                    operation_id=ctx.operation_id,
                    provider_idempotency_key=key,
                    input_identity_digest=ctx.input_identity_digest,
                    status="accepted",
                    payload={"operationId": ctx.operation_id, "key": key, "status": "accepted"},
                    accepted_at=self.clock(),
                )
                self._receipts[key] = receipt
        if fail_after_accept:
            raise TimeoutError("receipt dropped after provider acceptance")
        return receipt

    def lookup(self, key: str) -> ProbeResult:
        with self._lock:
            if self.probe_mode == "inconclusive":
                return ProbeResult(ProbeStatus.UNKNOWN, {"definitive": False})
            if self.probe_mode == "not_found_ambiguous":
                return ProbeResult(ProbeStatus.NOT_FOUND, {"definitive": False})
            if self.probe_mode == "not_found_definitive":
                return ProbeResult(ProbeStatus.NOT_FOUND, {"definitive": True})
            if key in self._window_expired:
                return ProbeResult(
                    ProbeStatus.UNKNOWN,
                    {"definitive": False, "reason": "idempotency_window_expired"},
                )
            existing = self._receipts.get(key)
            if existing is not None:
                return ProbeResult(ProbeStatus.FOUND, dict(existing.payload))
            return ProbeResult(ProbeStatus.NOT_FOUND, {"definitive": False})


class ProviderReconciler:
    # Sample: Probe R31 by stable operation ID. Return FOUND or UNKNOWN when unprovable.
    def __init__(
        self,
        provider: FakeIdempotentProvider,
        key_by_effect: Mapping[str, str] | None = None,
    ) -> None:
        self._provider = provider
        self._key_by_effect = dict(key_by_effect or {})

    def bind(self, effect_key: str, provider_idempotency_key: str) -> None:
        self._key_by_effect[effect_key] = provider_idempotency_key

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        op_key = self._key_by_effect.get(effect_key) or str(
            request.get("provider_idempotency_key")
            or request.get("operation_id")
            or effect_key
        )
        return self._provider.lookup(op_key)


def stable_reservation_key(tenant: str, reservation_id: str, input_body: Mapping[str, Any]) -> str:
    # Sample: Compute key for T-ACME and R31 twice. Check identical op_ key.
    return "op_" + digest_of([tenant, "reservations", reservation_id, digest_of(dict(input_body))])[
        :24
    ]
