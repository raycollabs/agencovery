from __future__ import annotations

from pathlib import Path

import pytest

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.reconciliation import (
    FakeIdempotentProvider,
    ProviderReconciler,
    stable_reservation_key,
)
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents
from agencovery.model import (
    AgencoveryError,
    Decision,
    DispatchContext,
    EffectClass,
    ErrorCode,
    RunState,
    digest_of,
)
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

REV = "rev-g9-r31"


def _make_ctx(run_id: str, op_key: str, gen: int, body: dict[str, object]) -> DispatchContext:
    return DispatchContext(
        tenant="T-ACME",
        run_id=run_id,
        operation_id=op_key,
        effect_key=digest_of(["r31-step"]),
        provider_idempotency_key=op_key,
        resource="reservations/R31",
        operation="reserve",
        input_identity_digest=digest_of(body),
        generation=gen,
        attempt=1,
        fencing_supported=True,
    )


class G9ReconcileTests:
    def test_r31_receipt_loss_and_duplicate_delivery(self, tmp_path: Path) -> None:
        # Sample: Drop receipt after R31 acceptance. Replay duplicate. Check 1 accepted.
        body: dict[str, object] = {"reservation_id": "R31", "qty": 1}
        op_key = stable_reservation_key("T-ACME", "R31", body)
        provider = FakeIdempotentProvider(supports_fencing=True)
        clock = FileClock(tmp_path / "clock")
        store = SqliteStore(str(tmp_path / "g9_dup.db"), clock)
        try:
            run_id = store.create_run(
                tenant="T-ACME",
                request_key="R31-DUP",
                spec_digest=digest_of(body),
                pins={},
                code_revision=REV,
                max_micro_usd=100_000,
                requester="req",
                principal="prin",
            )
            claim = store.claim(tenant="T-ACME", worker="W1", code_revisions=[REV])
            assert claim is not None
            lease = LeaseKeeper(store, tenant="T-ACME", run_id=run_id, generation=1)
            runner = EffectRunner(lease)
            ctx1 = _make_ctx(run_id, op_key, 1, body)
            with pytest.raises(TimeoutError):
                runner.run_effect(
                    step="reserve-R31",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={**body, "operation_id": op_key},
                    call=lambda _k: EffectResult(
                        dict(provider.submit(ctx1, body, fail_after_accept=True).payload)
                    ),
                )
            assert provider.accepted == 1

            # Duplicate delivery inside idempotency window returns cached receipt.
            ctx2 = _make_ctx(run_id, op_key, 1, body)
            replay = provider.submit(ctx2, body)
            assert replay.operation_id == op_key
            assert provider.accepted == 1
            assert provider.duplicate_replays == 1

            # Reconciliation settles open intent as HAPPENED without another write.
            reconciler = ProviderReconciler(provider)
            events = store.read_events(run_id, tenant="T-ACME")
            view = fold(run_id, events, FoldView(run_id))
            out = resolve_open_intents(
                lease, view, UnknownPolicy(require_definitive_not_found=True), reconciler
            )
            assert len(out.resolved) == 1
            assert store.read_effects(run_id, tenant="T-ACME")[0].decision is Decision.HAPPENED
            assert provider.accepted == 1
        finally:
            store.close()

    def test_r31_expired_idempotency_requires_review(self, tmp_path: Path) -> None:
        # Sample: Accept R31, expire idempotency window, probe. Check NEEDS_REVIEW and 0 resends.
        body: dict[str, object] = {"reservation_id": "R31", "qty": 1}
        op_key = stable_reservation_key("T-ACME", "R31", body)
        now = {"t": 0}
        provider = FakeIdempotentProvider(
            supports_fencing=True, idempotency_window_seconds=60, clock=lambda: now["t"]
        )
        clock = FileClock(tmp_path / "clock")
        store = SqliteStore(str(tmp_path / "g9_exp.db"), clock)
        try:
            run_id = store.create_run(
                tenant="T-ACME",
                request_key="R31-EXP",
                spec_digest=digest_of(body),
                pins={},
                code_revision=REV,
                max_micro_usd=100_000,
                requester="req",
                principal="prin",
            )
            claim = store.claim(tenant="T-ACME", worker="W1", code_revisions=[REV])
            assert claim is not None
            lease = LeaseKeeper(store, tenant="T-ACME", run_id=run_id, generation=1)
            runner = EffectRunner(lease)
            ctx1 = _make_ctx(run_id, op_key, 1, body)
            with pytest.raises(TimeoutError):
                runner.run_effect(
                    step="reserve-R31",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={**body, "operation_id": op_key},
                    call=lambda _k: EffectResult(
                        dict(provider.submit(ctx1, body, fail_after_accept=True).payload)
                    ),
                )
            now["t"] = 120
            provider.expire_idempotency_key(op_key)
            reconciler = ProviderReconciler(provider)
            events = store.read_events(run_id, tenant="T-ACME")
            view = fold(run_id, events, FoldView(run_id))
            out = resolve_open_intents(
                lease, view, UnknownPolicy(require_definitive_not_found=True), reconciler
            )
            assert out.review_code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
            assert store.get_run(run_id, tenant="T-ACME").state is RunState.NEEDS_REVIEW
            assert provider.accepted == 1
        finally:
            store.close()

    def test_stale_generation_rejected_by_provider(self) -> None:
        # Sample: Advance R31 to gen 2. Submit as gen 1. Check STALE_GENERATION and 0 accepted.
        body: dict[str, object] = {"reservation_id": "R31", "qty": 1}
        op_key = stable_reservation_key("T-ACME", "R31", body)
        provider = FakeIdempotentProvider(supports_fencing=True)
        provider.advance_generation("R-31", 2)
        with pytest.raises(AgencoveryError) as exc:
            provider.submit(_make_ctx("R-31", op_key, 1, body), body)
        assert exc.value.code is ErrorCode.STALE_GENERATION
        assert provider.accepted == 0
