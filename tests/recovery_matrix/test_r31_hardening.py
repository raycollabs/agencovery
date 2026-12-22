from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agencovery.engine.anchor import AnchorCoordinator, FakeAnchorSink, verify_anchor
from agencovery.engine.dispatch import (
    ControlledDispatcher,
    FakeFencingGateway,
    ReadOnlyCancelSignal,
)
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents
from agencovery.model import (
    AgencoveryError,
    AnchorStatus,
    DispatchContext,
    EffectClass,
    EffectState,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
    RunState,
    digest_of,
)
from agencovery.redact.rules import RuleRedactor
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock
from agencovery.testing.fault_matrix import ScriptedTarget

REV = "rev-g7-r31"


def _create(store: SqliteStore, tenant: str, key: str) -> str:
    return store.create_run(
        tenant=tenant,
        request_key=key,
        spec_digest=digest_of({"reservation": key}),
        pins={},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="req",
        principal="prin",
    )


class G7R31Tests:
    def test_r31_interrupted_reservation_hardening(self, tmp_path: Path) -> None:
        # Sample: Reserve R31 with token CANARY31. Drop after provider acceptance.
        # Sample: Check 1 acceptance, open intent, zero CANARY31 in store, and ANCHORED prefix.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "r31.db")
        target = ScriptedTarget(tmp_path / "target_r31.json")
        policy = PayloadPolicy(
            redactor=RuleRedactor(known=frozenset({"CANARY31"})),
            approved_replay_fields={"EXTERNAL_UNSAFE": frozenset({"reservation_id", "qty"})},
        )
        store = SqliteStore(db, clock)
        try:
            run_id = _create(store, "T-ACME", "R31")
            claim = store.claim(tenant="T-ACME", worker="W1", code_revisions=[REV])
            assert claim is not None
            lease = LeaseKeeper(store, tenant="T-ACME", run_id=run_id, generation=1)
            runner = EffectRunner(lease, payload_policy=policy)
            with pytest.raises(TimeoutError):
                runner.run_effect(
                    step="reserve-R31",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={"reservation_id": "R31", "qty": 1, "token": "CANARY31"},
                    call=lambda k: EffectResult(target.attempt_accept(k, fail_after_accept=True)),
                )
            assert target.snapshot()["accepted"] == 1
            effs = store.read_effects(run_id, tenant="T-ACME")
            assert len(effs) == 1 and effs[0].state is EffectState.INTENT

            with pytest.raises(AgencoveryError) as exc:
                runner.run_effect(
                    step="reserve-R31",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={"reservation_id": "R31", "qty": 1, "token": "CANARY31"},
                    call=lambda k: EffectResult(target.attempt_accept(k)),
                )
            assert exc.value.code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
            assert target.snapshot()["accepted"] == 1

            raw_db = Path(db).read_bytes()
            assert b"CANARY31" not in raw_db

            class UnknownProbe:
                def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
                    return ProbeResult(ProbeStatus.UNKNOWN, {})

            events = store.read_events(run_id, tenant="T-ACME")
            view = fold(run_id, events, FoldView(run_id))
            out = resolve_open_intents(
                lease,
                view,
                UnknownPolicy(require_definitive_not_found=True),
                UnknownProbe(),
                payload_policy=policy,
            )
            assert out.review_code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
            assert store.get_run(run_id, tenant="T-ACME").state is RunState.NEEDS_REVIEW

            sink = FakeAnchorSink()
            coord = AnchorCoordinator(sink, cadence_events=1, max_unanchored_interval=5)
            last_ev = store.read_events(run_id, tenant="T-ACME")[-1]
            receipt = coord.maybe_checkpoint(
                tenant_ref="T-ACME",
                run_id=run_id,
                seq=last_ev.seq,
                chain_digest=last_ev.digest,
                now=datetime.now(UTC),
                terminal=True,
            )
            assert receipt is not None
            ver = verify_anchor(
                sink,
                tenant_ref="T-ACME",
                run_id=run_id,
                seq=last_ev.seq,
                local_chain_digest=last_ev.digest,
                keys=sink.keys,
            )
            assert ver.status is AnchorStatus.ANCHORED
        finally:
            store.close()

    def test_r31_concurrent_takeover_and_cancel(self, tmp_path: Path) -> None:
        # Sample: Expire W1 on R31. Race W2 and W3. Check 1 gen-2 winner and W1 cancel/fence.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "r31_race.db")
        seed = SqliteStore(db, clock)
        try:
            run_id = _create(seed, "T-ACME", "R31-RACE")
            first = seed.claim(tenant="T-ACME", worker="W1", code_revisions=[REV], lease_seconds=10)
            assert first is not None and first.run.generation == 1
        finally:
            seed.close()

        clock.advance(20)
        barrier = threading.Barrier(2, timeout=5.0)
        winners: list[Any] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(name: str) -> None:
            s = SqliteStore(db, clock)
            try:
                barrier.wait()
                got = s.claim(tenant="T-ACME", worker=name, code_revisions=[REV], lease_seconds=30)
                if got is not None:
                    with lock:
                        winners.append(got)
            except BaseException as exc:
                with lock:
                    errors.append(exc)
            finally:
                s.close()

        t1 = threading.Thread(target=worker, args=("W2",))
        t2 = threading.Thread(target=worker, args=("W3",))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        assert not errors, errors
        assert len(winners) == 1 and winners[0].run.generation == 2

        gw = FakeFencingGateway(supports_fencing=True)
        gw.advance_generation(run_id, 2)
        cancel_ev = threading.Event()
        cancel_ev.set()
        sig = ReadOnlyCancelSignal(cancel_ev)
        ctx_stale = DispatchContext(
            tenant="T-ACME",
            run_id=run_id,
            operation_id="op_R31",
            effect_key=digest_of(["r31"]),
            provider_idempotency_key="op_R31",
            resource="reservations/R31",
            operation="reserve",
            input_identity_digest=digest_of({"id": "R31"}),
            generation=1,
            attempt=1,
            fencing_supported=True,
        )
        with pytest.raises(AgencoveryError) as exc:
            ControlledDispatcher(gw).dispatch(ctx_stale, {"id": "R31"}, sig)
        assert exc.value.code is ErrorCode.DISPATCH_CANCELLED
        assert gw.accepted == 0
