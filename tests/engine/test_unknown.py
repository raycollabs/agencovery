from typing import Any

import pytest
from engine_support import TENANT, Env, make_env

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents, resolve_review
from agencovery.model import (
    AgencoveryError,
    Decision,
    EffectClass,
    EffectState,
    ErrorCode,
    EventKind,
    ProbeResult,
    ProbeStatus,
    Reservation,
    RunState,
    digest_of,
)


class Probe:
    def __init__(self, status: ProbeStatus, result: dict[str, Any] | None = None) -> None:
        # Sample: Make a probe that finds email E-9 with result {"sent": true}.
        self.status = status
        self.result = result or {}
        self.asked: list[str] = []

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        self.asked.append(effect_key)
        return ProbeResult(self.status, self.result)


def crash_with_open(cls: EffectClass, reserve: int = 0, cap: int = 100_000) -> tuple[Env, str]:
    # Sample: W1 opens an intent for step "step-1". W1 crashes. W2 claims generation 2.
    env = make_env(cap=cap)
    env.claim("W1")
    key = env.intent("step-1", cls, reserve=reserve, request={"order": "B-77"})
    env.clock.advance(31)
    env.claim("W2")
    return env, key


def lease_for(env: Env) -> LeaseKeeper:
    return LeaseKeeper(
        env.store,
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
    )


def view_of(env: Env) -> FoldView:
    return fold(env.run_id, env.store.read_events(env.run_id, tenant=TENANT))


def effect_of(env: Env, key: str) -> Any:
    return [r for r in env.store.read_effects(env.run_id, tenant=TENANT) if r.effect_key == key][-1]


class TestUnknownRule:
    def test_model_call_counts_reserve_and_retries(self) -> None:
        # Sample: Crash in a model call of 40000. HELD_UNKNOWN keeps 40000. Retry is attempt 2.
        env, key = crash_with_open(EffectClass.MODEL_CALL, reserve=40_000)
        out = resolve_open_intents(lease_for(env), view_of(env))
        assert out.resolved == (key,) and out.review_key is None
        assert effect_of(env, key).reservation == Reservation.HELD_UNKNOWN
        assert env.store.get_run(env.run_id, tenant=TENANT).reserved_micro_usd == 40_000
        runner = EffectRunner(lease_for(env), view_of(env))
        found = runner.run_effect(
            step="step-1",
            safety_class=EffectClass.MODEL_CALL,
            request={"order": "B-77"},
            call=lambda k: EffectResult({"text": "buy 100"}, 25_000),
            reserve_micro_usd=40_000,
        )
        assert found.attempt == 2
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.reserved_micro_usd, run.charged_micro_usd) == (40_000, 25_000)

    def test_hold_policy_model_call_needs_review(self) -> None:
        # Sample: Policy hold for MODEL_CALL. The run is NEEDS_REVIEW with MODEL_CALL_UNKNOWN.
        env, key = crash_with_open(EffectClass.MODEL_CALL, reserve=40_000)
        policy = UnknownPolicy(hold=frozenset({EffectClass.MODEL_CALL}))
        out = resolve_open_intents(lease_for(env), view_of(env), policy)
        assert (out.review_key, out.review_code) == (key, ErrorCode.MODEL_CALL_UNKNOWN)
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.wait_code) == (RunState.NEEDS_REVIEW, ErrorCode.MODEL_CALL_UNKNOWN)
        assert effect_of(env, key).state == EffectState.INTENT

    def test_model_call_without_budget_for_retry_needs_review(self) -> None:
        # Sample: Cap 60000. The unknown call holds 40000. A retry needs 40000 more. Review.
        env, key = crash_with_open(EffectClass.MODEL_CALL, reserve=40_000, cap=60_000)
        out = resolve_open_intents(lease_for(env), view_of(env))
        assert out.review_code == ErrorCode.MODEL_CALL_UNKNOWN and out.review_key == key
        assert env.state() == RunState.NEEDS_REVIEW.value
        assert effect_of(env, key).reservation == Reservation.HELD

    def test_idempotent_booking_retries_with_the_same_key(self) -> None:
        # Sample: Crash before the receipt of lot 1. Resolve NOT_HAPPENED. Retry with one booking.
        env, key = crash_with_open(EffectClass.EXTERNAL_IDEMPOTENT)
        out = resolve_open_intents(lease_for(env), view_of(env))
        assert out.resolved == (key,)
        broker: dict[str, int] = {}

        def book(k: str) -> EffectResult:
            broker[k] = broker.get(k, 0) + 1
            return EffectResult({"booking": "B-77"})

        found = EffectRunner(lease_for(env), view_of(env)).run_effect(
            step="step-1",
            safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
            request={"order": "B-77"},
            call=book,
        )
        assert found.effect_key == key and found.attempt == 2
        assert broker == {key: 1}

    def test_hold_policy_idempotent_needs_review(self) -> None:
        # Sample: Policy hold for EXTERNAL_IDEMPOTENT. EFFECT_OUTCOME_UNKNOWN. No retry.
        env, _ = crash_with_open(EffectClass.EXTERNAL_IDEMPOTENT)
        policy = UnknownPolicy(hold=frozenset({EffectClass.EXTERNAL_IDEMPOTENT}))
        out = resolve_open_intents(lease_for(env), view_of(env), policy)
        assert out.review_code == ErrorCode.EFFECT_OUTCOME_UNKNOWN

    @pytest.mark.parametrize("cls", [EffectClass.PURE_READ, EffectClass.LOCAL_WRITE])
    def test_read_and_local_write_run_again(self, cls: EffectClass) -> None:
        # Sample: Crash in the write of booking.md. Resolve NOT_HAPPENED. The write runs again.
        env, key = crash_with_open(cls)
        out = resolve_open_intents(lease_for(env), view_of(env))
        assert out.resolved == (key,)
        assert effect_of(env, key).decision == Decision.NOT_HAPPENED
        assert effect_of(env, key).reservation == Reservation.RELEASED

    def test_unsafe_write_uses_the_probe_result_as_receipt(self) -> None:
        # Sample: Email E-9 left no receipt. The probe finds it. HAPPENED. The memo holds it.
        env, key = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        probe = Probe(ProbeStatus.FOUND, {"sent": True, "id": "E-9"})
        out = resolve_open_intents(lease_for(env), view_of(env), None, probe)
        assert out.resolved == (key,) and probe.asked == [key]
        memo = view_of(env).memo
        assert memo[key].result_digest == digest_of({"sent": True, "id": "E-9"})
        assert effect_of(env, key).decision == Decision.HAPPENED

    def test_unsafe_write_not_found_runs_again(self) -> None:
        # Sample: The probe finds no email E-9. Resolve NOT_HAPPENED. The send runs again.
        env, key = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        out = resolve_open_intents(
            lease_for(env), view_of(env), None, Probe(ProbeStatus.NOT_FOUND, {"definitive": True})
        )
        assert out.resolved == (key,)
        assert effect_of(env, key).decision == Decision.NOT_HAPPENED

    @pytest.mark.parametrize("status", [ProbeStatus.UNKNOWN, ProbeStatus.NOT_FOUND, None])
    def test_unsafe_write_without_answer_needs_review(self, status: ProbeStatus | None) -> None:
        # Sample: The probe says UNKNOWN, or no probe exists. The run needs review.
        env, key = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        probe = None if status is None else Probe(status)
        out = resolve_open_intents(lease_for(env), view_of(env), None, probe)
        assert (out.review_key, out.review_code) == (key, ErrorCode.EFFECT_OUTCOME_UNKNOWN)
        assert env.state() == RunState.NEEDS_REVIEW.value

    def test_stale_worker_cannot_resolve(self) -> None:
        # Sample: W1 is fenced. W1 resolves lot 1. Raise STALE_GENERATION. The effect stays open.
        env, key = crash_with_open(EffectClass.PURE_READ)
        old = LeaseKeeper(
            env.store, tenant=TENANT, run_id=env.run_id, generation=1, sleep=lambda _s: None
        )
        with pytest.raises(AgencoveryError) as caught:
            resolve_open_intents(old, view_of(env))
        assert caught.value.code == ErrorCode.STALE_GENERATION
        assert effect_of(env, key).state == EffectState.INTENT

    def test_repeat_of_resolution_is_idempotent(self) -> None:
        # Sample: Resolve the open read two times. The second call finds nothing open.
        env, key = crash_with_open(EffectClass.PURE_READ)
        first = resolve_open_intents(lease_for(env), view_of(env))
        second = resolve_open_intents(lease_for(env), view_of(env))
        assert first.resolved == (key,) and second.resolved == ()
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds.count(EventKind.EFFECT_RESOLVED) == 1


class TestReview:
    def held_booking(self) -> tuple[Env, str]:
        env, key = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        resolve_open_intents(lease_for(env), view_of(env))
        return env, key

    def test_requester_and_principal_cannot_resolve_own_review(self) -> None:
        # Sample: U-ANA and agent-trade settle the review of B-77. Both get PERMISSION_DENIED.
        env, key = self.held_booking()
        for actor in ("U-ANA", "agent-trade"):
            with pytest.raises(AgencoveryError) as caught:
                resolve_review(
                    env.store,
                    tenant=TENANT,
                    run_id=env.run_id,
                    effect_key=key,
                    decision=Decision.NOT_HAPPENED,
                    actor=actor,
                )
            assert caught.value.code == ErrorCode.PERMISSION_DENIED
        assert env.state() == RunState.NEEDS_REVIEW.value

    def test_happened_records_result_and_continues(self) -> None:
        # Sample: O-7 says the email E-9 was sent. Run is PENDING. The next claim has the result.
        env, key = self.held_booking()
        event = resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=key,
            decision=Decision.HAPPENED,
            actor="O-7",
            result={"sent": True, "id": "E-9"},
        )
        assert event.kind == EventKind.REVIEW_RESOLVED
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.wait_code) == (RunState.PENDING, None)
        env.claim("W3")
        assert view_of(env).memo[key].result_digest == digest_of({"sent": True, "id": "E-9"})

    def test_repeat_of_resolution_returns_first_event(self) -> None:
        # Sample: O-7 sends the same resolution twice. The second call returns the first event.
        env, key = self.held_booking()
        args: dict[str, Any] = {
            "tenant": TENANT,
            "run_id": env.run_id,
            "effect_key": key,
            "decision": Decision.NOT_HAPPENED,
            "actor": "O-7",
        }
        first = resolve_review(env.store, **args)
        second = resolve_review(env.store, review_seq=None, **args)
        assert first == second

    def test_different_decision_after_resolution_is_refused(self) -> None:
        # Sample: O-7 said NOT_HAPPENED. O-7 now says HAPPENED. Raise ALREADY_RECORDED.
        env, key = self.held_booking()
        base: dict[str, Any] = {"tenant": TENANT, "run_id": env.run_id, "effect_key": key}
        resolve_review(env.store, decision=Decision.NOT_HAPPENED, actor="O-7", **base)
        with pytest.raises(AgencoveryError) as caught:
            resolve_review(
                env.store, decision=Decision.HAPPENED, actor="O-7", result={"x": 1}, **base
            )
        assert caught.value.code == ErrorCode.ALREADY_RECORDED

    def test_stop_ends_the_run(self) -> None:
        # Sample: O-7 stops the run. It ends FAILED with OPERATOR_STOP.
        env, key = self.held_booking()
        resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=key,
            decision=Decision.STOP,
            actor="O-7",
        )
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.end_code) == (RunState.FAILED, ErrorCode.OPERATOR_STOP)

    def test_continue_lets_the_next_recovery_retry_a_held_effect(self) -> None:
        # Sample: Policy hold. O-7 says CONTINUE. The next recovery resolves NOT_HAPPENED.
        env, key = crash_with_open(EffectClass.EXTERNAL_IDEMPOTENT)
        policy = UnknownPolicy(hold=frozenset({EffectClass.EXTERNAL_IDEMPOTENT}))
        resolve_open_intents(lease_for(env), view_of(env), policy)
        resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=key,
            decision=Decision.CONTINUE,
            actor="O-7",
        )
        env.claim("W3")
        out = resolve_open_intents(lease_for(env), view_of(env), policy)
        assert out.resolved == (key,) and out.review_key is None

    def test_review_of_unknown_key_is_not_found(self) -> None:
        # Sample: O-7 settles a key with no NEEDS_REVIEW event. Raise NOT_FOUND.
        env, _ = self.held_booking()
        with pytest.raises(AgencoveryError) as caught:
            resolve_review(
                env.store,
                tenant=TENANT,
                run_id=env.run_id,
                effect_key=digest_of("lot-9"),
                decision=Decision.NOT_HAPPENED,
                actor="O-7",
            )
        assert caught.value.code == ErrorCode.NOT_FOUND

    def test_model_call_not_charged_releases_the_reserve(self) -> None:
        # Sample: Held model call of 40000. O-7 says NOT_CHARGED. The reserve falls to 0.
        env, key = crash_with_open(EffectClass.MODEL_CALL, reserve=40_000)
        policy = UnknownPolicy(hold=frozenset({EffectClass.MODEL_CALL}))
        resolve_open_intents(lease_for(env), view_of(env), policy)
        resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=key,
            decision=Decision.NOT_CHARGED,
            actor="O-7",
        )
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.reserved_micro_usd, run.charged_micro_usd) == (0, 0)


class TestA2aClass:
    def test_a2a_call_with_a_probe_hit_uses_the_probe_result(self) -> None:
        # Sample: A call to agent AG-2 left no receipt. The probe finds it. HAPPENED. Memo holds it.
        env, key = crash_with_open(EffectClass.A2A_CALL)
        probe = Probe(ProbeStatus.FOUND, {"task": "T-9", "state": "done"})
        out = resolve_open_intents(lease_for(env), view_of(env), None, probe)
        assert out.resolved == (key,) and probe.asked == [key]
        assert effect_of(env, key).decision == Decision.HAPPENED

    def test_a2a_call_without_a_probe_needs_review(self) -> None:
        # Sample: A call to agent AG-2 left no receipt and no probe exists. The run needs review.
        env, key = crash_with_open(EffectClass.A2A_CALL)
        out = resolve_open_intents(lease_for(env), view_of(env), None, None)
        assert out.review_key == key
        assert out.review_code == ErrorCode.EFFECT_OUTCOME_UNKNOWN

    def test_unsafe_probe_unknown_and_errors_and_review_retry(self) -> None:
        # Sample: Probe throws RuntimeError or UNKNOWN. Run waits for review. Bad error re-raises.
        from engine_support import Flaky

        env1, key1 = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        out1 = resolve_open_intents(
            lease_for(env1), view_of(env1), None, Probe(ProbeStatus.UNKNOWN)
        )
        assert (out1.review_key, out1.review_code) == (key1, ErrorCode.EFFECT_OUTCOME_UNKNOWN)

        class RaisingProbe:
            def __init__(self, exc: Exception) -> None:
                self.exc = exc

            def probe(self, _k: str, _req: dict[str, Any]) -> ProbeResult:
                raise self.exc

        env2, key2 = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        out2 = resolve_open_intents(
            lease_for(env2), view_of(env2), None, RaisingProbe(RuntimeError("net"))
        )
        assert out2.review_key == key2

        env3, _ = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        with pytest.raises(AgencoveryError) as caught:
            resolve_open_intents(
                lease_for(env3),
                view_of(env3),
                None,
                RaisingProbe(AgencoveryError(ErrorCode.BAD_ARGUMENT, "bad")),
            )
        assert caught.value.code == ErrorCode.BAD_ARGUMENT

        env4 = make_env()
        env4.claim("W1")
        req_digest = env4.store.put_payload(tenant=TENANT, data=b"[1, 2]")
        k4 = env4.key("email-non-dict")
        env4.store.write_intent(
            env4.run_id,
            1,
            tenant=TENANT,
            effect_key=k4,
            attempt=1,
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            request_digest=req_digest,
            request_payload_digest=req_digest,
            reserve_micro_usd=0,
        )
        env4.clock.advance(31)
        env4.claim("W2")
        seen_req: list[dict[str, Any]] = []

        class CaptureProbe:
            def probe(self, _k: str, req: dict[str, Any]) -> ProbeResult:
                seen_req.append(req)
                return ProbeResult(ProbeStatus.NOT_FOUND, {"definitive": True})

        assert resolve_open_intents(
            lease_for(env4), view_of(env4), None, CaptureProbe()
        ).resolved == (k4,)
        assert seen_req == [{}]

        env5, k5 = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        resolve_open_intents(lease_for(env5), view_of(env5))
        flaky = Flaky(env5.store)
        flaky.fail["resolve_review"] = [ErrorCode.STORE_UNAVAILABLE]
        sleeps: list[float] = []
        ev = resolve_review(
            flaky,  # type: ignore[arg-type]
            tenant=TENANT,
            run_id=env5.run_id,
            effect_key=k5,
            decision=Decision.CONTINUE,
            actor="O-7",
            sleep=sleeps.append,
        )
        assert ev.kind == EventKind.REVIEW_RESOLVED and sleeps == [0.05]

        env6, k6 = crash_with_open(EffectClass.EXTERNAL_UNSAFE)
        resolve_open_intents(lease_for(env6), view_of(env6))
        flaky2 = Flaky(env6.store)
        flaky2.fail["resolve_review"] = [ErrorCode.STORE_UNAVAILABLE] * 3
        sleeps2: list[float] = []
        with pytest.raises(AgencoveryError) as caught2:
            resolve_review(
                flaky2,  # type: ignore[arg-type]
                tenant=TENANT,
                run_id=env6.run_id,
                effect_key=k6,
                decision=Decision.STOP,
                actor="O-7",
                sleep=sleeps2.append,
            )
        assert caught2.value.code == ErrorCode.STORE_UNAVAILABLE and sleeps2 == [0.05, 0.10]
