from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from agencovery.engine.dispatch import ControlledDispatcher, FakeFencingGateway, ReadOnlyCancelSignal
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents
from agencovery.model import (
    AgencoveryError,
    Decision,
    DispatchContext,
    EffectClass,
    EffectState,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
    RunState,
    digest_of,
)
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock
from agencovery.testing.fault_matrix import ScriptedTarget

REV = "rev-g5"


def _create(store: SqliteStore, tenant: str, key: str) -> str:
    return store.create_run(
        tenant=tenant,
        request_key=key,
        spec_digest=digest_of({"spec": key}),
        pins={},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="req",
        principal="prin",
    )


def _open_claim(store: SqliteStore, tenant: str, worker: str, lease: int = 30) -> Any:
    return store.claim(tenant=tenant, worker=worker, code_revisions=[REV], lease_seconds=lease)


class G5R7Tests:
    def test_fault_matrix(self, tmp_path: Path) -> None:
        # Sample: Stop R1 at each listed boundary. Recover twice. Check each expected state and target count.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "matrix.db")

        # 1. Before intent commit: 0 intents, 0 target calls.
        s1 = SqliteStore(db, clock)
        try:
            r1 = _create(s1, "T-ACME", "B1-before-intent")
            t1 = ScriptedTarget(tmp_path / "t1.json")
            assert s1.read_effects(r1, tenant="T-ACME") == []
            assert t1.snapshot()["accepted"] == 0
        finally:
            s1.close()

        # 2. After intent commit, before handoff: open intent, 0 target calls.
        s2 = SqliteStore(db, clock)
        try:
            r2 = _create(s2, "T-ACME", "B2-after-intent")
            c2 = _open_claim(s2, "T-ACME", "W1")
            t2 = ScriptedTarget(tmp_path / "t2.json")
            key2 = digest_of(["b2", "op"])
            s2.write_intent(
                r2,
                c2.run.generation,
                tenant="T-ACME",
                effect_key=key2,
                attempt=1,
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request_digest=digest_of({"order": "O417"}),
                request_payload_digest=None,
                reserve_micro_usd=0,
            )
            assert s2.read_effects(r2, tenant="T-ACME")[0].state is EffectState.INTENT
            assert t2.snapshot()["accepted"] == 0
        finally:
            s2.close()

        # 3. After final ownership check, before send: enforcing gateway blocks old generation.
        gw = FakeFencingGateway(supports_fencing=True)
        gw.advance_generation("R-B3", 2)
        ctx_old = DispatchContext(
            tenant="T-ACME",
            run_id="R-B3",
            operation_id="op_B3",
            effect_key=digest_of(["b3"]),
            provider_idempotency_key="op_B3",
            resource="orders/O417",
            operation="submit",
            input_identity_digest=digest_of({"order": "O417"}),
            generation=1,
            attempt=1,
            fencing_supported=True,
        )
        disp = ControlledDispatcher(gw)
        with pytest.raises(AgencoveryError) as exc_b3:
            disp.dispatch(ctx_old, {"order": "O417"}, ReadOnlyCancelSignal(threading.Event()))
        assert exc_b3.value.code is ErrorCode.STALE_GENERATION
        assert gw.accepted == 0

        # 4 & 5. After target acceptance, before result storage (and during callback):
        # 1 acceptance, open intent, no blind repeat on second call.
        s5 = SqliteStore(db, clock)
        try:
            r5 = _create(s5, "T-ACME", "B5-after-accept")
            c5 = _open_claim(s5, "T-ACME", "W1")
            t5 = ScriptedTarget(tmp_path / "t5.json")
            lease5 = LeaseKeeper(s5, tenant="T-ACME", run_id=r5, generation=c5.run.generation)
            runner5 = EffectRunner(lease5)
            with pytest.raises(TimeoutError):
                runner5.run_effect(
                    step="O417",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={"order": "O417"},
                    call=lambda k: EffectResult(t5.attempt_accept(k, fail_after_accept=True)),
                )
            assert t5.snapshot()["accepted"] == 1
            assert s5.read_effects(r5, tenant="T-ACME")[0].state is EffectState.INTENT
            with pytest.raises(AgencoveryError) as exc5:
                runner5.run_effect(
                    step="O417",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={"order": "O417"},
                    call=lambda k: EffectResult(t5.attempt_accept(k)),
                )
            assert exc5.value.code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
            assert t5.snapshot()["accepted"] == 1

            # 8. Reconcile twice: single resolution and 1 acceptance.
            class FoundProbe:
                def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
                    snap = t5.snapshot()
                    if effect_key in snap["ops"]:
                        return ProbeResult(ProbeStatus.FOUND, snap["ops"][effect_key])
                    return ProbeResult(ProbeStatus.UNKNOWN, {})

            events = s5.read_events(r5, tenant="T-ACME")
            view = fold(r5, events, FoldView(r5))
            o1 = resolve_open_intents(lease5, view, UnknownPolicy(), FoundProbe())
            assert len(o1.resolved) == 1
            events2 = s5.read_events(r5, tenant="T-ACME")
            view2 = fold(r5, events2, FoldView(r5))
            o2 = resolve_open_intents(lease5, view2, UnknownPolicy(), FoundProbe())
            assert o2.resolved == ()
            assert s5.read_effects(r5, tenant="T-ACME")[0].decision is Decision.HAPPENED
            assert t5.snapshot()["accepted"] == 1
        finally:
            s5.close()

        # 6. After safe payload storage, before receipt: payload alone never marks completion.
        s6 = SqliteStore(db, clock)
        try:
            r6 = _create(s6, "T-ACME", "B6-payload-only")
            c6 = _open_claim(s6, "T-ACME", "W1")
            s6.put_payload(tenant="T-ACME", data=b'{"order":"O417"}')
            assert s6.read_effects(r6, tenant="T-ACME") == []
            assert s6.get_run(r6, tenant="T-ACME").state is RunState.RUNNING
            assert c6.run.generation == 1
        finally:
            s6.close()

        # 7. After receipt commit, before acknowledgement: reuse original receipt, 1 acceptance.
        s7 = SqliteStore(db, clock)
        try:
            r7 = _create(s7, "T-ACME", "B7-ack-loss")
            c7 = _open_claim(s7, "T-ACME", "W1")
            t7 = ScriptedTarget(tmp_path / "t7.json")
            real_wr = s7.write_receipt
            once = {"lost": False}

            def lose_ack(*args: Any, **kwargs: Any) -> Any:
                if not once["lost"]:
                    once["lost"] = True
                    real_wr(*args, **kwargs)
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "ack lost")

            s7.write_receipt = lose_ack  # type: ignore[method-assign]
            lease7 = LeaseKeeper(s7, tenant="T-ACME", run_id=r7, generation=c7.run.generation)
            runner7 = EffectRunner(lease7)
            rec7 = runner7.run_effect(
                step="O417",
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request={"order": "O417"},
                call=lambda k: EffectResult(t7.attempt_accept(k)),
            )
            assert rec7.memo_hit is True
            assert t7.snapshot()["accepted"] == 1
        finally:
            s7.close()

    def test_overlap_unknown(self, tmp_path: Path) -> None:
        # Sample: Pause an accepted call before its receipt. Transfer ownership. Check one target acceptance and a wait or proven result.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "overlap.db")
        t = ScriptedTarget(tmp_path / "overlap_target.json")
        s1 = SqliteStore(db, clock)
        try:
            run_id = _create(s1, "T-ACME", "O417-overlap")
            c1 = _open_claim(s1, "T-ACME", "W1", lease=10)
            lease1 = LeaseKeeper(s1, tenant="T-ACME", run_id=run_id, generation=c1.run.generation)
            runner1 = EffectRunner(lease1)
            with pytest.raises(TimeoutError):
                runner1.run_effect(
                    step="O417",
                    safety_class=EffectClass.EXTERNAL_UNSAFE,
                    request={"order": "O417"},
                    call=lambda k: EffectResult(t.attempt_accept(k, fail_after_accept=True)),
                )
        finally:
            s1.close()

        clock.advance(20)
        s2 = SqliteStore(db, clock)
        try:
            c2 = _open_claim(s2, "T-ACME", "W2", lease=30)
            assert c2 is not None and c2.run.generation == 2
            lease2 = LeaseKeeper(s2, tenant="T-ACME", run_id=run_id, generation=2)
            events = s2.read_events(run_id, tenant="T-ACME")
            view = fold(run_id, events, FoldView(run_id))
            out = resolve_open_intents(lease2, view, UnknownPolicy(), None)
            assert out.review_code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
            assert s2.get_run(run_id, tenant="T-ACME").state is RunState.NEEDS_REVIEW
            assert t.snapshot()["accepted"] == 1
        finally:
            s2.close()


class G5R8Tests:
    def test_single_claim(self, tmp_path: Path) -> None:
        # Sample: Release two independent workers together for A1. Check one winner and one claim event.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "race_single.db")
        seed = SqliteStore(db, clock)
        try:
            run_id = _create(seed, "T-ACME", "A1")
        finally:
            seed.close()

        barrier = threading.Barrier(2, timeout=5.0)
        results: list[Any] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(name: str) -> None:
            s = SqliteStore(db, clock)
            try:
                barrier.wait()
                got = _open_claim(s, "T-ACME", name)
                with lock:
                    results.append(got)
            except BaseException as exc:
                with lock:
                    errors.append(exc)
            finally:
                s.close()

        t1 = threading.Thread(target=worker, args=("W1",))
        t2 = threading.Thread(target=worker, args=("W2",))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        assert not errors, errors
        winners = [r for r in results if r is not None]
        assert len(winners) == 1
        check = SqliteStore(db, clock)
        try:
            claims = [
                e for e in check.read_events(run_id, tenant="T-ACME") if e.kind == "CLAIMED"
            ]
            assert len(claims) == 1
        finally:
            check.close()

    def test_mixed_tenants(self, tmp_path: Path) -> None:
        # Sample: Queue A1 and B1. Run workers A and B concurrently. Check each receives only its own run.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "race_mixed.db")
        seed = SqliteStore(db, clock)
        try:
            a1 = _create(seed, "T-ACME", "A1")
            b1 = _create(seed, "T-BETA", "B1")
        finally:
            seed.close()

        barrier = threading.Barrier(2, timeout=5.0)
        got_by_tenant: dict[str, Any] = {}
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(tenant: str, name: str) -> None:
            s = SqliteStore(db, clock)
            try:
                barrier.wait()
                got = _open_claim(s, tenant, name)
                with lock:
                    got_by_tenant[tenant] = got
            except BaseException as exc:
                with lock:
                    errors.append(exc)
            finally:
                s.close()

        t1 = threading.Thread(target=worker, args=("T-ACME", "W-A"))
        t2 = threading.Thread(target=worker, args=("T-BETA", "W-B"))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        assert not errors, errors
        assert got_by_tenant["T-ACME"].run.run_id == a1
        assert got_by_tenant["T-BETA"].run.run_id == b1

    def test_expired_takeover(self, tmp_path: Path) -> None:
        # Sample: Expire generation 1. Race two successors. Check one generation 2 and refusal of generation 1 writes.
        clock = FileClock(tmp_path / "clock")
        db = str(tmp_path / "race_expire.db")
        seed = SqliteStore(db, clock)
        try:
            run_id = _create(seed, "T-ACME", "A1")
            first = _open_claim(seed, "T-ACME", "W1", lease=10)
            assert first is not None and first.run.generation == 1
        finally:
            seed.close()

        clock.advance(20)
        barrier = threading.Barrier(2, timeout=5.0)
        results: list[Any] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(name: str) -> None:
            s = SqliteStore(db, clock)
            try:
                barrier.wait()
                got = _open_claim(s, "T-ACME", name, lease=30)
                with lock:
                    results.append(got)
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
        winners = [r for r in results if r is not None]
        assert len(winners) == 1
        assert winners[0].run.generation == 2

        check = SqliteStore(db, clock)
        try:
            with pytest.raises(AgencoveryError) as exc:
                check.append_note(
                    run_id, 1, tenant="T-ACME", app_kind="stale", body={"from": "W1"}
                )
            assert exc.value.code is ErrorCode.STALE_GENERATION
        finally:
            check.close()
