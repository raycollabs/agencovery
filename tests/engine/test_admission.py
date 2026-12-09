import pytest
from engine_support import REV, TENANT, make_env

from agencovery.engine.admission import ClaimRequest, EffectRequest
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.recovery import recover
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, EventKind, RunState


class Hook:
    def __init__(self, claim: object = True, effect: object = True) -> None:
        # Sample: Make a hook that allows claims and refuses effects. Count each call.
        self.claim = claim
        self.effect = effect
        self.claims: list[ClaimRequest] = []
        self.effects: list[EffectRequest] = []

    def before_claim(self, request: ClaimRequest) -> bool:
        self.claims.append(request)
        if isinstance(self.claim, Exception):
            raise self.claim
        return self.claim is True

    def before_effect(self, request: EffectRequest) -> bool:
        self.effects.append(request)
        if isinstance(self.effect, Exception):
            raise self.effect
        return self.effect is True


def book(runner: EffectRunner, calls: list[str]) -> None:
    def call(key: str) -> EffectResult:
        calls.append(key)
        return EffectResult({"booking": "B-77", "lot": 1})

    runner.run_effect(
        step="lot-1",
        safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
        request={"order": "B-77", "lot": 1, "shares": 100},
        call=call,
    )


def runner_with(hook: Hook | None) -> tuple[EffectRunner, object]:
    env = make_env()
    env.claim("W1")
    lease = LeaseKeeper(
        env.store,
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
    )
    return EffectRunner(lease, admission=hook), env


class TestAdmission:
    def test_refusal_before_claim_leaves_the_run_pending(self) -> None:
        # Sample: Hook refuses W1 for B-77. Raise PERMISSION_DENIED. The run stays PENDING.
        env = make_env()
        hook = Hook(claim=False)
        with pytest.raises(AgencoveryError) as caught:
            recover(env.store, tenant=TENANT, worker="W1", code_revisions=[REV], admission=hook)
        assert caught.value.code == ErrorCode.PERMISSION_DENIED
        assert env.state() == RunState.PENDING.value
        assert hook.claims[0].worker == "W1"
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds == [EventKind.RUN_CREATED]

    def test_refusal_before_effect_writes_no_intent(self) -> None:
        # Sample: Hook refuses lot-1 of B-77. Raise PERMISSION_DENIED. No call. No intent event.
        hook = Hook(effect=False)
        runner, env = runner_with(hook)
        calls: list[str] = []
        with pytest.raises(AgencoveryError) as caught:
            book(runner, calls)
        assert caught.value.code == ErrorCode.PERMISSION_DENIED
        assert calls == []
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]  # type: ignore[attr-defined]
        assert EventKind.EFFECT_INTENT not in kinds
        assert hook.effects[0].safety_class == EffectClass.EXTERNAL_IDEMPOTENT

    def test_raising_hook_is_a_refusal_with_no_payload_text(self) -> None:
        # Sample: Hook raises ValueError("sell 100 B-77"). Detail has the class only.
        hook = Hook(effect=ValueError("sell 100 B-77"))
        runner, _ = runner_with(hook)
        with pytest.raises(AgencoveryError) as caught:
            book(runner, [])
        assert caught.value.code == ErrorCode.PERMISSION_DENIED
        assert "ValueError" in caught.value.detail
        assert "B-77" not in caught.value.detail
        env = make_env()
        with pytest.raises(AgencoveryError) as claim_caught:
            recover(
                env.store,
                tenant=TENANT,
                worker="W1",
                code_revisions=[REV],
                admission=Hook(claim=RuntimeError("secret")),
            )
        assert claim_caught.value.code == ErrorCode.PERMISSION_DENIED
        assert "secret" not in claim_caught.value.detail
        assert env.state() == RunState.PENDING.value

    def test_default_no_hook_keeps_the_old_behaviour(self) -> None:
        # Sample: Claim B-77 and book lot 1 with no hook. The run is RUNNING. One call happens.
        env = make_env()
        found = recover(env.store, tenant=TENANT, worker="W1", code_revisions=[REV])
        assert found is not None and found.running and found.runner is not None
        calls: list[str] = []
        book(found.runner, calls)
        assert len(calls) == 1

    def test_allowing_hook_lets_claim_and_effect_pass(self) -> None:
        # Sample: Hook allows both. The run is RUNNING. Lot 1 books once. The hook sees 1 effect.
        env = make_env()
        hook = Hook()
        found = recover(env.store, tenant=TENANT, worker="W1", code_revisions=[REV], admission=hook)
        assert found is not None and found.runner is not None
        calls: list[str] = []
        book(found.runner, calls)
        assert len(calls) == 1 and len(hook.effects) == 1
