from typing import Any

import pytest
from engine_support import PRINCIPAL, REQUESTER, REV, TENANT, Env, make_env

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.recovery import recover
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents, resolve_review
from agencovery.model import (
    AgencoveryError,
    Decision,
    EffectClass,
    ErrorCode,
    EventKind,
    RecoveryPolicy,
    RunState,
    digest_of,
)
from agencovery.store.memory import MemoryStore


def runner_at(env: Env) -> EffectRunner:
    # Sample: W1 dies. The lease ends. The next worker claims the run and folds the events.
    env.clock.advance(31)
    env.claim(f"W{env.generation + 1}")
    events = env.store.read_events(env.run_id, tenant=TENANT)
    lease = LeaseKeeper(
        env.store,
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
    )
    return EffectRunner(lease, fold(env.run_id, events))


def read(runner: EffectRunner, step: str, rev: int, calls: list[str]) -> Any:
    return runner.run_effect(
        step=step,
        safety_class=EffectClass.PURE_READ,
        request={"doc": step, "rev": rev},
        call=lambda key: calls.append(key) or EffectResult({"rev": rev}),
    )


class TestSupersede:
    def test_supersede_at_g2_then_crash_gives_memo_hit_at_g3(self) -> None:
        # Sample: g1 reads R-7 rev 1. g2 reads R-7 rev 2 and crashes. g3 reads rev 2. No call.
        env = make_env()
        env.claim("W1")
        first = EffectRunner(
            LeaseKeeper(
                env.store,
                tenant=TENANT,
                run_id=env.run_id,
                generation=1,
                sleep=lambda _s: None,
            )
        )
        calls: list[str] = []
        read(first, "rule", 1, calls)
        second = runner_at(env)
        live = read(second, "rule", 2, calls)
        assert not live.memo_hit and len(calls) == 2
        third = runner_at(env)
        again = read(third, "rule", 2, calls)
        assert again.memo_hit and again.effect_key == live.effect_key and len(calls) == 2

    def test_same_step_twice_with_new_request_gives_bad_argument(self) -> None:
        # Sample: Step "rule" runs with rev 1. The same step runs again with rev 2. BAD_ARGUMENT.
        env = make_env()
        env.claim("W1")
        runner = EffectRunner(
            LeaseKeeper(
                env.store,
                tenant=TENANT,
                run_id=env.run_id,
                generation=1,
                sleep=lambda _s: None,
            )
        )
        calls: list[str] = []
        read(runner, "rule", 1, calls)
        with pytest.raises(AgencoveryError) as caught:
            read(runner, "rule", 2, calls)
        assert caught.value.code == ErrorCode.BAD_ARGUMENT


class TestTenantScope:
    def test_recover_uses_the_tenant_of_the_claimed_run(self) -> None:
        # Sample: T-BETA has run B-81. A worker calls recover with T-ACME -> None.
        # Calling recover with T-BETA claims B-81 and uses T-BETA on the lease.
        store = MemoryStore()
        run_id = store.create_run(
            tenant="T-BETA",
            request_key="B-81",
            spec_digest=digest_of("S-TRADE-CASH"),
            pins={"model": "m-1"},
            code_revision=REV,
            max_micro_usd=100_000,
            requester=REQUESTER,
            principal=PRINCIPAL,
            recovery_policy=RecoveryPolicy.ON,
            max_resumes=3,
        )
        assert recover(store, tenant=TENANT, worker="W1", code_revisions=[REV]) is None
        found = recover(store, tenant="T-BETA", worker="W1", code_revisions=[REV])
        assert found is not None and found.running
        assert found.lease.tenant == "T-BETA" and found.run.run_id == run_id


class TestHoldClasses:
    def test_hold_is_ignored_for_a_local_write_and_a_read(self) -> None:
        # Sample: Policy hold has LOCAL_WRITE. A write of booking.md is open. Resolve NOT_HAPPENED.
        for cls in (EffectClass.LOCAL_WRITE, EffectClass.PURE_READ):
            env = make_env()
            env.claim("W1")
            key = env.intent("step-1", cls, request={"file": "booking.md"})
            env.clock.advance(31)
            env.claim("W2")
            lease = LeaseKeeper(
                env.store,
                tenant=TENANT,
                run_id=env.run_id,
                generation=env.generation,
                sleep=lambda _s: None,
            )
            view = fold(env.run_id, env.store.read_events(env.run_id, tenant=TENANT))
            out = resolve_open_intents(lease, view, UnknownPolicy(hold=frozenset({cls})))
            assert out.resolved == (key,) and out.review_key is None
            assert env.state() == RunState.RECOVERING.value


class TestOperatorActor:
    def test_continue_after_unknown_unsafe_effect_writes_the_operator_actor(self) -> None:
        # Sample: Email E-9 is open with no probe. O-7 says CONTINUE. The resolution names O-7.
        env = make_env()
        env.claim("W1")
        key = env.intent("email-9", EffectClass.EXTERNAL_UNSAFE, request={"mail": "E-9"})
        env.clock.advance(31)
        env.claim("W2")

        def lease() -> LeaseKeeper:
            return LeaseKeeper(
                env.store,
                tenant=TENANT,
                run_id=env.run_id,
                generation=env.generation,
                sleep=lambda _s: None,
            )

        def view() -> FoldView:
            return fold(env.run_id, env.store.read_events(env.run_id, tenant=TENANT))

        first = resolve_open_intents(lease(), view())
        assert first.review_code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
        resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=key,
            decision=Decision.CONTINUE,
            actor="O-7",
        )
        env.clock.advance(31)
        env.claim("W3")
        out = resolve_open_intents(lease(), view())
        assert out.resolved == (key,)
        resolved = [
            e
            for e in env.store.read_events(env.run_id, tenant=TENANT)
            if e.kind == EventKind.EFFECT_RESOLVED
        ]
        assert [e.body["actor"] for e in resolved] == ["O-7"]


class TestCheckpointDerivedFlags:
    def test_local_write_and_booking_count_without_a_manual_note(self, tmp_path: Any) -> None:
        # Sample: C1 saves a blob. Write booking.md with no note. C2 saves a new blob.
        from fakes import FakeBlobs, FakeSnapshotter

        from agencovery.engine.checkpoint import Checkpointer

        env = make_env()
        env.claim()
        (tmp_path / "booking.md").write_text("B-77: lot 1 of 100 shares")
        runner = EffectRunner(
            LeaseKeeper(
                env.store,
                tenant=TENANT,
                run_id=env.run_id,
                generation=env.generation,
                sleep=lambda _s: None,
            )
        )
        snap = FakeSnapshotter(FakeBlobs())
        cp = Checkpointer(runner, snap, tmp_path)
        first = cp.take({"turn": 1})
        assert not cp.due()
        runner.run_effect(
            step="lot-1",
            safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
            request={"lot": 1},
            call=lambda key: EffectResult({"ok": 1}),
        )
        assert cp.due()
        (tmp_path / "booking.md").write_text("B-77: lots 1 and 2")
        runner.run_effect(
            step="write-1",
            safety_class=EffectClass.LOCAL_WRITE,
            request={"file": "booking.md"},
            call=lambda key: EffectResult({}),
        )
        second = cp.take({"turn": 2})
        assert snap.saved == 2 and second.blob_digest != first.blob_digest
