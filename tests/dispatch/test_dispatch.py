import threading
import time
from collections.abc import Mapping
from typing import Any

import pytest

from agencovery.engine.dispatch import (
    ControlledDispatcher,
    DispatchOutcomeUnknown,
    FakeFencingGateway,
    LegacyCallbackAdapter,
    OperationRegistry,
    ReadOnlyCancelSignal,
)
from agencovery.model import AgencoveryError, DispatchContext, ErrorCode, digest_of


def _ctx(op_id: str, gen: int, effect_key: str, input_digest: str) -> DispatchContext:
    return DispatchContext(
        tenant="T-ACME",
        run_id="R-TRADE-O417",
        operation_id=op_id,
        effect_key=effect_key,
        provider_idempotency_key=op_id,
        resource="orders/O417",
        operation="submit_order",
        input_identity_digest=input_digest,
        generation=gen,
        attempt=1,
        fencing_supported=True,
    )


class G3R3Tests:
    def test_stable_operation(self) -> None:
        # Sample: Resume O417 in generation 2 after a new checkpoint. Check the provider key matches
        # generation 1.
        reg = OperationRegistry()
        in_d = digest_of({"order": "O417", "qty": 1})
        b1 = reg.register_or_verify(
            tenant="T-ACME",
            resource="orders/O417",
            operation="submit_order",
            input_identity_digest=in_d,
        )
        # Same business op under generation 2 / new effect key keeps identical provider key.
        b2 = reg.register_or_verify(
            tenant="T-ACME",
            resource="orders/O417",
            operation="submit_order",
            input_identity_digest=in_d,
            operation_id=b1.operation_id,
        )
        assert b1.provider_idempotency_key == b2.provider_idempotency_key

        # Changed input under existing operation_id must fail closed.
        with pytest.raises(AgencoveryError) as exc:
            reg.register_or_verify(
                tenant="T-ACME",
                resource="orders/O417",
                operation="submit_order",
                input_identity_digest=digest_of({"order": "O417", "qty": 2}),
                operation_id=b1.operation_id,
            )
        assert exc.value.code is ErrorCode.OPERATION_CONFLICT

    def test_stale_dispatch(self) -> None:
        # Sample: Pause W1 before the gateway. Claim with W2 after expiry. Resume W1. Check zero W1
        # sends.
        gw = FakeFencingGateway(supports_fencing=True)
        in_d = digest_of({"order": "O417", "qty": 1})
        ev_w1 = threading.Event()
        authority = {"gen": 1}
        dispatcher = ControlledDispatcher(
            gw, authority_check=lambda c: c.generation == authority["gen"]
        )
        ctx_w1 = _ctx("op_O417", 1, digest_of({"step": 1}), in_d)
        # W2 claims generation 2 before W1 reaches send.
        authority["gen"] = 2
        gw.advance_generation("R-TRADE-O417", 2)
        with pytest.raises(AgencoveryError) as exc:
            dispatcher.dispatch(ctx_w1, {"qty": 1}, ReadOnlyCancelSignal(ev_w1))
        assert exc.value.code is ErrorCode.STALE_GENERATION
        assert gw.attempts == 0
        assert gw.accepted == 0

        # Also check direct gateway fence rejects stale generation even if preflight raced.
        with pytest.raises(AgencoveryError) as exc2:
            gw.send(ctx_w1, {"qty": 1}, ReadOnlyCancelSignal(ev_w1))
        assert exc2.value.code is ErrorCode.STALE_GENERATION
        assert gw.accepted == 0


class G3R5Tests:
    def test_cancel_signal(self) -> None:
        # Sample: Block a cooperative callback. Signal lease loss. Check cancellation before the
        # configured deadline.
        ev = threading.Event()
        sig = ReadOnlyCancelSignal(ev, deadline_monotonic=time.monotonic() + 2.0)
        observed = threading.Event()

        def worker() -> None:
            if sig.wait(timeout=1.5):
                observed.set()

        t = threading.Thread(target=worker)
        t.start()
        ev.set()
        t.join(timeout=1.0)
        assert observed.is_set()
        assert sig.is_cancelled()

    def test_uninterruptible(self) -> None:
        # Sample: Let an accepted call ignore cancellation. Expire its deadline. Check UNKNOWN and
        # no second call.
        calls = {"count": 0}
        release = threading.Event()

        def slow_cb(key: str, req: Mapping[str, Any]) -> Mapping[str, Any]:
            calls["count"] += 1
            release.wait(timeout=1.0)
            return {"ok": True}

        adapter = LegacyCallbackAdapter(slow_cb)
        ev = threading.Event()
        sig = ReadOnlyCancelSignal(ev, deadline_monotonic=time.monotonic() + 0.08)
        ctx = _ctx("op_O417_slow", 1, digest_of({"step": 2}), digest_of({"order": "O417"}))
        with pytest.raises(DispatchOutcomeUnknown) as exc:
            adapter.send(ctx, {"qty": 1}, sig, timeout_seconds=0.1)
        release.set()
        assert exc.value.code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert calls["count"] == 1
