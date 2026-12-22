from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agencovery.engine.lease import LeaseKeeper
from agencovery.model import AgencoveryError, DispatchContext, ErrorCode, digest_of
from agencovery.ports.dispatch import CancellationSignal, DispatchGateway


class DispatchOutcomeUnknown(AgencoveryError):  # noqa: N818
    def __init__(self, detail: str = "") -> None:
        super().__init__(ErrorCode.EFFECT_OUTCOME_UNKNOWN, detail)


class ReadOnlyCancelSignal:
    # Sample: Pass to cooperative handlers. Reads cancellation event and deadline; cannot mutate or
    # clear.
    def __init__(
        self,
        event: threading.Event,
        *,
        deadline_monotonic: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._event = event
        self._deadline = deadline_monotonic
        self._monotonic = monotonic

    @classmethod
    def from_lease(
        cls,
        lease: LeaseKeeper,
        *,
        deadline_monotonic: float | None = None,
    ) -> ReadOnlyCancelSignal:
        dl = deadline_monotonic if deadline_monotonic is not None else lease.deadline_monotonic
        return cls(lease._lost, deadline_monotonic=dl, monotonic=lease._monotonic)

    @property
    def deadline_monotonic(self) -> float | None:
        return self._deadline

    def is_cancelled(self) -> bool:
        if self._event.is_set():
            return True
        return self._deadline is not None and self._monotonic() >= self._deadline

    def remaining_seconds(self) -> float | None:
        if self._deadline is None:
            return None
        return max(0.0, self._deadline - self._monotonic())

    def wait(self, timeout: float | None = None) -> bool:
        rem = self.remaining_seconds()
        if timeout is None:
            eff = rem
        elif rem is None:
            eff = timeout
        else:
            eff = min(timeout, rem)
        return self._event.wait(eff) or self.is_cancelled()

    def check(self) -> None:
        if self.is_cancelled():
            raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, "lease lost or deadline reached")


def derive_operation_id(
    *,
    tenant: str,
    resource: str,
    operation: str,
    input_identity_digest: str,
) -> str:
    # Stable across worker, checkpoint, generation, and candidate changes.
    return "op_" + digest_of([tenant, resource, operation, input_identity_digest])[:24]


@dataclass(frozen=True)
class OperationBinding:
    operation_id: str
    tenant: str
    resource: str
    operation: str
    input_identity_digest: str
    provider_idempotency_key: str


class OperationRegistry:
    # Trusted host registry binding operation_id -> immutable input identity.
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bindings: dict[str, OperationBinding] = {}

    def register_or_verify(
        self,
        *,
        tenant: str,
        resource: str,
        operation: str,
        input_identity_digest: str,
        operation_id: str | None = None,
    ) -> OperationBinding:
        op_id = operation_id or derive_operation_id(
            tenant=tenant,
            resource=resource,
            operation=operation,
            input_identity_digest=input_identity_digest,
        )
        with self._lock:
            existing = self._bindings.get(op_id)
            if existing is not None:
                if (
                    existing.tenant != tenant
                    or existing.resource != resource
                    or existing.operation != operation
                    or existing.input_identity_digest != input_identity_digest
                ):
                    raise AgencoveryError(
                        ErrorCode.OPERATION_CONFLICT,
                        f"operation_id {op_id} bound to different immutable inputs",
                    )
                return existing
            binding = OperationBinding(
                operation_id=op_id,
                tenant=tenant,
                resource=resource,
                operation=operation,
                input_identity_digest=input_identity_digest,
                provider_idempotency_key=op_id,
            )
            self._bindings[op_id] = binding
            return binding


@dataclass
class FakeFencingGateway:
    # Fake target gateway tracking attempts vs accepted operations and optional generation fencing.
    supports_fencing: bool = True
    _lock: threading.Lock = field(default_factory=threading.Lock)
    attempts: int = 0
    accepted: int = 0
    current_generation: dict[str, int] = field(default_factory=dict)
    results_by_key: dict[str, dict[str, Any]] = field(default_factory=dict)
    history: list[tuple[str, int, str]] = field(default_factory=list)

    def advance_generation(self, run_id: str, generation: int) -> None:
        with self._lock:
            self.current_generation[run_id] = max(
                self.current_generation.get(run_id, 0), generation
            )

    def send(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
        cancel: CancellationSignal,
    ) -> Mapping[str, Any]:
        with self._lock:
            self.attempts += 1
            self.history.append((ctx.run_id, ctx.generation, ctx.provider_idempotency_key))
            if self.supports_fencing:
                cur = self.current_generation.get(ctx.run_id, ctx.generation)
                if ctx.generation < cur:
                    raise AgencoveryError(
                        ErrorCode.STALE_GENERATION,
                        f"gateway rejected generation {ctx.generation} < {cur}",
                    )
                self.current_generation[ctx.run_id] = cur
            if ctx.provider_idempotency_key in self.results_by_key:
                return dict(self.results_by_key[ctx.provider_idempotency_key])
            cancel.check()
            self.accepted += 1
            res = {
                "status": "accepted",
                "operationId": ctx.operation_id,
                "key": ctx.provider_idempotency_key,
            }
            self.results_by_key[ctx.provider_idempotency_key] = res
            return dict(res)


class ControlledDispatcher:
    def __init__(
        self,
        gateway: DispatchGateway,
        *,
        authority_check: Callable[[DispatchContext], bool] | None = None,
    ) -> None:
        self._gateway = gateway
        self._authority_check = authority_check

    def dispatch(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
        cancel: CancellationSignal,
    ) -> Mapping[str, Any]:
        # Latest enforceable preflight check before send.
        cancel.check()
        if self._authority_check is not None and not self._authority_check(ctx):
            raise AgencoveryError(
                ErrorCode.STALE_GENERATION,
                f"authority refused generation {ctx.generation} for {ctx.run_id}",
            )
        cancel.check()
        result = self._gateway.send(ctx, request, cancel)
        # Do not let a stale owner advance state after return.
        if cancel.is_cancelled():
            raise DispatchOutcomeUnknown(
                f"cancelled or expired after dispatch for {ctx.operation_id}"
            )
        return result


class LegacyCallbackAdapter:
    # Wraps a non-cooperative callback with bounded wait; timeout preserves UNKNOWN rather than
    # claiming cancellation.
    def __init__(self, fn: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]) -> None:
        self._fn = fn

    def send(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
        cancel: CancellationSignal,
        *,
        timeout_seconds: float = 0.2,
    ) -> Mapping[str, Any]:
        cancel.check()
        done = threading.Event()
        holder: dict[str, Any] = {}

        def _worker() -> None:
            try:
                holder["result"] = self._fn(ctx.provider_idempotency_key, request)
            except BaseException as exc:
                holder["error"] = exc
            finally:
                done.set()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        deadline = time.monotonic() + timeout_seconds
        while not done.is_set():
            if cancel.is_cancelled() or time.monotonic() >= deadline:
                raise DispatchOutcomeUnknown(
                    f"legacy handler did not complete before deadline for {ctx.operation_id}"
                )
            cancel.wait(timeout=min(0.01, max(0.001, deadline - time.monotonic())))
        if "error" in holder:
            raise holder["error"]
        if cancel.is_cancelled():
            raise DispatchOutcomeUnknown(
                f"cancelled after legacy handler returned for {ctx.operation_id}"
            )
        result: Mapping[str, Any] = holder["result"]
        return result
