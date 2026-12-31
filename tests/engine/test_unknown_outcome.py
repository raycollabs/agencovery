from pathlib import Path
from typing import Any

import pytest
from engine_support import REV, TENANT, Env, make_env
from test_effects import runner_for

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.recovery import recover
from agencovery.engine.unknown import resolve_review
from agencovery.model import (
    AgencoveryError,
    Decision,
    DefiniteFailure,
    EffectClass,
    EffectState,
    ErrorCode,
    Outcome,
    ProbeResult,
    ProbeStatus,
    RunState,
    digest_of,
)

REQUEST = {"order": "B-77", "lot": 1, "shares": 100}


class Probe:
    def __init__(self, status: ProbeStatus, result: dict[str, Any] | None = None) -> None:
        # Sample: Probe answers FOUND with booking B-77. Count 1 probe call.
        self.status = status
        self.result = result or {}
        self.calls = 0

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        self.calls += 1
        return ProbeResult(self.status, self.result)


def unsafe(runner: EffectRunner, ledger: list[str], fail: Exception | None = None) -> Any:
    def call(key: str) -> EffectResult:
        ledger.append(key)
        if fail is not None:
            raise fail
        return EffectResult({"booking": "B-77"})

    return runner.run_effect(
        step="lot-1", safety_class=EffectClass.EXTERNAL_UNSAFE, request=REQUEST, call=call
    )


def timed_out(env: Env, ledger: list[str]) -> EffectRunner:
    # Sample: Book lot 1 as EXTERNAL_UNSAFE. The target books and raises TimeoutError.
    env.claim("W1")
    runner = runner_for(env)
    with pytest.raises(TimeoutError):
        unsafe(runner, ledger, TimeoutError("broker"))
    return runner


def recover_w2(env: Env, probe: Probe | None = None) -> Any:
    env.clock.advance(31)
    return recover(
        env.store,
        tenant=TENANT,
        worker="W2",
        code_revisions=[REV],
        workspace=Path("."),
        reconciler=probe,
    )


class TestUnknownOutcome:
    def new_env(self) -> Env:
        # Sample: Make a run on the store of the test. Get an Env with a claimable run.
        return make_env()

    def test_unsafe_call_that_raises_timeout_is_not_retried(self) -> None:
        # Sample: Book lot-1 as unsafe. The target times out. Book again. The ledger has 1 row.
        env, ledger = self.new_env(), list[str]()
        runner = timed_out(env, ledger)
        with pytest.raises(AgencoveryError) as caught:
            unsafe(runner, ledger)
        assert caught.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert len(ledger) == 1
        records = env.store.read_effects(env.run_id, tenant=TENANT)
        assert [(r.attempt, r.state) for r in records] == [(1, EffectState.INTENT)]

    def test_unsafe_timeout_then_new_worker_goes_to_review(self) -> None:
        # Sample: The same timeout. W2 recovers with no probe. NEEDS_REVIEW. Ledger has 1 row.
        env, ledger = self.new_env(), list[str]()
        timed_out(env, ledger)
        found = recover_w2(env)
        assert found.run.state == RunState.NEEDS_REVIEW
        assert found.run.wait_code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert len(ledger) == 1

    def test_unsafe_timeout_with_found_probe_uses_original_result(self) -> None:
        # Sample: The same timeout. The probe finds B-77. W2 resumes. W2 does not call the target.
        env, ledger = self.new_env(), list[str]()
        timed_out(env, ledger)
        probe = Probe(ProbeStatus.FOUND, {"booking": "B-77"})
        found = recover_w2(env, probe)
        assert found.running and probe.calls == 1
        again = unsafe(found.runner, ledger)
        assert again.result == {"booking": "B-77"} and len(ledger) == 1

    def test_definite_failure_allows_a_retry(self) -> None:
        # Sample: The target refuses with a 4xx. Receipt ERROR. Attempt 2 is OK. Ledger has 1 row.
        env, ledger = self.new_env(), list[str]()
        env.claim("W1")
        runner = runner_for(env)
        with pytest.raises(DefiniteFailure):
            unsafe(runner, [], DefiniteFailure("refused"))
        first = env.store.read_effects(env.run_id, tenant=TENANT)
        assert (first[0].outcome, first[0].attempt) == (Outcome.ERROR, 1)
        assert unsafe(runner, ledger).attempt == 2
        assert len(ledger) == 1

    def test_operator_answer_reaches_an_external_operation(self) -> None:
        # Sample: R31 is unknown. O-7 says HAPPENED with booking B-77. W3 gets B-77. 1 send.
        env, sends = self.new_env(), list[str]()

        class Lost:
            supports_fencing = False

            def send(self, ctx: Any, request: Any, cancel: Any) -> dict[str, Any]:
                sends.append(ctx.effect_key)
                raise TimeoutError("receipt lost")

        def reserve(runner: EffectRunner) -> Any:
            return runner.run_external(
                operation_id="R31",
                resource="lot-2",
                operation="reserve",
                request=REQUEST,
                gateway=Lost(),
            )

        env.claim("W1")
        with pytest.raises(TimeoutError):
            reserve(runner_for(env))
        assert recover_w2(env).run.state == RunState.NEEDS_REVIEW
        resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=sends[0],
            decision=Decision.HAPPENED,
            actor="O-7",
            result={"booking": "B-77"},
        )
        found = recover_w2(env)
        assert found.running
        assert reserve(found.runner).result == {"booking": "B-77"} and len(sends) == 1

    def test_result_serialization_failure_after_dispatch_stays_open(self) -> None:
        # Sample: The target books and returns 1.5. The runner cannot store it. No second call.
        env, ledger = self.new_env(), list[str]()
        env.claim("W1")
        runner = runner_for(env)

        def call(key: str) -> EffectResult:
            ledger.append(key)
            return EffectResult({"score": 1.5})

        with pytest.raises(AgencoveryError) as first:
            runner.run_effect(
                step="lot-1",
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request=REQUEST,
                call=call,
            )
        assert first.value.code == ErrorCode.FLOAT_IN_HASHED_BODY
        with pytest.raises(AgencoveryError) as second:
            unsafe(runner, ledger)
        assert second.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert len(ledger) == 1


def model(runner: EffectRunner, step: str, fail: Exception | None = None, charge: int = 0) -> Any:
    # Sample: Ask the model for turn-1 with reserve 60000. Get the reply and the charge.
    def call(key: str) -> EffectResult:
        if fail is not None:
            raise fail
        return EffectResult({"reply": "ok"}, charge)

    return runner.run_effect(
        step=step,
        safety_class=EffectClass.MODEL_CALL,
        request={"prompt": step},
        call=call,
        reserve_micro_usd=60_000,
    )


class TestModelReserve:
    def new_env(self) -> Env:
        # Sample: Make a run with a cap of 100000. Get an Env with a claimable run.
        return make_env()

    def test_timeout_keeps_the_reserve(self) -> None:
        # Sample: Cap 100000, reserve 60000. The model call times out. Reserved 60000, charged 0.
        env = self.new_env()
        env.claim("W1")
        with pytest.raises(TimeoutError):
            model(runner_for(env), "turn-1", TimeoutError("model"))
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.reserved_micro_usd, run.charged_micro_usd) == (60_000, 0)

    def test_second_call_refused_when_cap_has_no_room(self) -> None:
        # Sample: After the timeout, ask turn-2 with reserve 60000. Raise BUDGET_EXCEEDED. No call.
        env = self.new_env()
        env.claim("W1")
        runner = runner_for(env)
        with pytest.raises(TimeoutError):
            model(runner, "turn-1", TimeoutError("model"))
        with pytest.raises(AgencoveryError) as caught:
            model(runner, "turn-2")
        assert caught.value.code == ErrorCode.BUDGET_EXCEEDED
        with pytest.raises(AgencoveryError) as again:
            model(runner, "turn-1")
        assert again.value.code in (ErrorCode.BUDGET_EXCEEDED, ErrorCode.EFFECT_OUTCOME_UNKNOWN)

    def test_late_receipt_settles_the_held_reserve(self) -> None:
        # Sample: Turn-1 times out with reserve 60000. A late receipt charges 40000. Reserved 0.
        env = self.new_env()
        env.claim("W1")
        with pytest.raises(TimeoutError):
            model(runner_for(env), "turn-1", TimeoutError("model"))
        open_intent = env.store.read_effects(env.run_id, tenant=TENANT)[0]
        env.store.write_receipt(
            env.run_id,
            env.generation,
            tenant=TENANT,
            effect_key=open_intent.effect_key,
            attempt=1,
            outcome=Outcome.OK,
            error_class=None,
            result_digest=digest_of({"reply": "late"}),
            result_payload_digest=None,
            charge_micro_usd=40_000,
        )
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.reserved_micro_usd, run.charged_micro_usd) == (0, 40_000)
