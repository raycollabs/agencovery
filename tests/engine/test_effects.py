from typing import Any

import pytest
from engine_support import REV, TENANT, Env, Flaky, make_env

from agencovery.engine.dispatch import FakeFencingGateway
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import (
    AgencoveryError,
    EffectClass,
    EffectState,
    ErrorCode,
    EventKind,
    Outcome,
    RunState,
)


def runner_for(env: Env, store: Any = None) -> EffectRunner:
    lease = LeaseKeeper(
        store or env.store,
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
    )
    return EffectRunner(lease)


def resumed_runner(env: Env) -> EffectRunner:
    # Sample: W1 crashes. The lease ends. W2 claims generation 2. The runner holds the fold.
    env.clock.advance(31)
    env.claim("W2")
    events = env.store.read_events(env.run_id, tenant=TENANT)
    lease = LeaseKeeper(
        env.store,
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
    )
    return EffectRunner(lease, fold(env.run_id, events))


def book(runner: EffectRunner, lot: int, calls: list[str], step: str | None = None) -> Any:
    def call(key: str) -> EffectResult:
        calls.append(key)
        return EffectResult({"booking": "B-77", "lot": lot, "shares": 100})

    return runner.run_effect(
        step=step,
        safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
        request={"order": "B-77", "lot": lot, "shares": 100},
        call=call,
    )


class TestEffects:
    def test_direct(self) -> None:
        # Sample: Send a password and receive a token. Check both stored bodies.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)
        runner.run_effect(
            step="book",
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            request={"data": [{"password": "sample-in"}]},
            call=lambda _: EffectResult({"data": [{"token": "sample-out"}]}),
        )
        events = env.store.read_events(env.run_id, tenant=TENANT)
        bodies = [
            env.store.get_payload(e.payload_digest, tenant=TENANT)
            for e in events
            if e.payload_digest
        ]
        assert len(bodies) >= 2
        assert all(b"sample-" not in b for b in bodies)

    def test_fresh_runner_after_acceptance(self) -> None:
        # Sample: Send E9. Make a new runner with no memo. Check one send.
        env = make_env()
        env.claim("W1")
        sends: list[str] = []

        def send(key: str) -> EffectResult:
            sends.append(key)
            return EffectResult({"id": "E9"})

        for hit in (False, True):
            recorded = runner_for(env).run_effect(
                step="E9", safety_class=EffectClass.EXTERNAL_UNSAFE, request={}, call=send
            )
            assert recorded.memo_hit == hit
        assert len(sends) == 1

    def test_anchor_run(self) -> None:
        # Sample: Claim R31. Save the last event. Restart. Check the same receipt.
        from datetime import UTC, datetime

        from agencovery.engine.anchor import AnchorCoordinator, FakeAnchorSink

        env = make_env()
        env.claim("W1")
        sink = FakeAnchorSink()

        def capture() -> Any:
            return AnchorCoordinator(sink).checkpoint_run(
                env.store, tenant=TENANT, run_id=env.run_id, now=datetime.now(UTC), terminal=True
            )

        first = capture()
        assert first and first == capture()
        assert first.chain_digest == env.store.read_events(env.run_id, tenant=TENANT)[-1].digest

    def test_stale(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Sample: Claim generation 2 after intent 1. Check zero sends from generation 1.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)
        gateway = FakeFencingGateway()
        write = env.store.write_intent

        def takeover(*args: Any, **kwargs: Any) -> Any:
            event = write(*args, **kwargs)
            env.clock.advance(31)
            env.claim("W2")
            return event

        monkeypatch.setattr(env.store, "write_intent", takeover)
        with pytest.raises(AgencoveryError) as exc:
            runner.run_external(
                operation_id="R31", resource="lot", operation="reserve", request={}, gateway=gateway
            )
        assert exc.value.code == ErrorCode.STALE_GENERATION
        assert gateway.attempts == 0

    def test_uncertain(self) -> None:
        # Sample: Lose the R31 response. Reconcile after takeover. Check one POST.
        from agencovery.engine.http_provider import (
            HttpProviderClient,
            HttpProviderReconciler,
            LocalHttpProviderServer,
        )
        from agencovery.engine.unknown import resolve_open_intents
        from agencovery.model import digest_of

        env = make_env()
        env.claim("W1")
        server = LocalHttpProviderServer()
        try:
            client = HttpProviderClient(server.base_url)
            server.fail_next_receipt(digest_of(["external/v1", TENANT, env.run_id, "R31"]))

            def submit(runner: EffectRunner) -> Any:
                return runner.run_external(
                    operation_id="R31",
                    resource="lot",
                    operation="reserve",
                    request={"qty": 1},
                    gateway=client,
                )

            with pytest.raises(TimeoutError):
                submit(runner_for(env))
            next_runner = resumed_runner(env)
            out = resolve_open_intents(
                next_runner.lease, next_runner.view, None, HttpProviderReconciler(client)
            )
            assert len(out.resolved) == 1
            assert submit(next_runner).memo_hit
            assert server.attempts == server.accepted == 1
        finally:
            server.close()

    def test_external_deadline(self) -> None:
        # Sample: Give R31 an expired deadline. Check zero sends and zero intents.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)
        gateway = FakeFencingGateway()
        with pytest.raises(AgencoveryError) as exc:
            runner.run_external(
                operation_id="R31",
                resource="lot",
                operation="reserve",
                request={},
                gateway=gateway,
                deadline_monotonic=0.0,
            )
        assert exc.value.code == ErrorCode.DISPATCH_CANCELLED
        assert gateway.attempts == 0
        assert not env.store.read_effects(env.run_id, tenant=TENANT)

    def test_external_replay(self) -> None:
        # Sample: Book R31 twice. Change the quantity from 1 to 2. Check one send.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)
        gateway = FakeFencingGateway()

        def book(qty: int) -> Any:
            return runner.run_external(
                operation_id="R31",
                resource="lot",
                operation="reserve",
                request={"qty": qty},
                gateway=gateway,
            )

        first = book(1)
        runner.start_segment(12)
        assert book(1).result == first.result
        with pytest.raises(AgencoveryError) as exc:
            book(2)
        assert exc.value.code == ErrorCode.OPERATION_CONFLICT
        assert gateway.attempts == 1

    def test_cancel(self) -> None:
        # Sample: Lose the lease after R31 reaches the gateway. Check one open intent.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)

        class Gateway(FakeFencingGateway):
            def send(self, ctx: Any, request: Any, cancel: Any) -> Any:
                result = super().send(ctx, request, cancel)
                runner.lease.mark_lost()
                assert cancel.wait(0)
                return result

        gateway = Gateway()
        with pytest.raises(AgencoveryError) as exc:
            runner.run_external(
                operation_id="R31", resource="lot", operation="reserve", request={}, gateway=gateway
            )
        assert exc.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
        with pytest.raises(AgencoveryError) as exc:
            resumed_runner(env).run_external(
                operation_id="R31", resource="lot", operation="reserve", request={}, gateway=gateway
            )
        assert exc.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert gateway.attempts == 1

    def test_intent_commits_before_the_call(self) -> None:
        # Sample: Book lot 1 of B-77. When the broker call runs, the log ends with EFFECT_INTENT.
        env = make_env()
        env.claim()
        seen: list[str] = []

        def call(key: str) -> EffectResult:
            seen.append(env.store.read_events(env.run_id, tenant=TENANT)[-1].kind)
            return EffectResult({"booking": "B-77"})

        runner_for(env).run_effect(
            step="lot-1",
            safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
            request={"lot": 1},
            call=call,
        )
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert seen == [EventKind.EFFECT_INTENT]
        assert kinds[-2:] == [EventKind.EFFECT_INTENT, EventKind.EFFECT_RECEIPT]

    def test_same_key_returns_the_stored_receipt(self) -> None:
        # Sample: Book lot 1 two times with step "lot-1". One broker call. Same result both times.
        env = make_env()
        env.claim()
        runner, calls = runner_for(env), []
        first = book(runner, 1, calls, "lot-1")
        again = book(runner, 1, calls, "lot-1")
        assert len(calls) == 1
        assert again.memo_hit and not first.memo_hit
        assert again.result == first.result == {"booking": "B-77", "lot": 1, "shares": 100}
        assert len(env.store.read_effects(env.run_id, tenant=TENANT)) == 1

    def test_memo_after_crash_returns_the_recorded_result(self) -> None:
        # Sample: W1 books lot 1. W2 resumes. W2 runs lot 1 again. No second broker call.
        env = make_env()
        env.claim("W1")
        calls: list[str] = []
        book(runner_for(env), 1, calls, "lot-1")
        second = resumed_runner(env)
        found = book(second, 1, calls, "lot-1")
        assert found.memo_hit and len(calls) == 1
        assert found.result is not None and found.result["lot"] == 1

    def test_ordinal_keys_are_distinct_and_restart_after_checkpoint(self) -> None:
        # Sample: Two effects with no step get "n:0" and "n:1". After a checkpoint "n:0" restarts.
        env = make_env()
        env.claim()
        runner, calls = runner_for(env), []
        book(runner, 1, calls)
        book(runner, 2, calls)
        assert len(set(calls)) == 2
        runner.start_segment(9)
        book(runner, 3, calls)
        assert calls[2] not in calls[:2]
        assert runner.segment_start == 9

    def test_stale_worker_makes_no_broker_call(self) -> None:
        # Sample: W1 is fenced after W2 claims. W1 books lot 1. The call raises. No broker call.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)
        env.clock.advance(31)
        assert env.store.claim(tenant=TENANT, worker="W2", code_revisions=[REV]) is not None
        calls: list[str] = []
        with pytest.raises(AgencoveryError) as caught:
            book(runner, 1, calls, "lot-1")
        assert caught.value.code == ErrorCode.STALE_GENERATION
        assert calls == []
        with pytest.raises(AgencoveryError):
            book(runner, 2, calls, "lot-2")

    def test_budget_cap_refuses_before_intent_and_call(self) -> None:
        # Sample: Cap 100000. Reserve 60000, charge 30000. Reserve 80000 raises BUDGET_EXCEEDED.
        env = make_env(cap=100_000)
        env.claim()
        runner, calls = runner_for(env), []

        def ask(step: str, reserve: int) -> Any:
            return runner.run_effect(
                step=step,
                safety_class=EffectClass.MODEL_CALL,
                request={"prompt": step},
                call=lambda key: calls.append(key) or EffectResult({"text": "ok"}, 30_000),
                reserve_micro_usd=reserve,
            )

        ask("turn-1", 60_000)
        before = len(env.store.read_events(env.run_id, tenant=TENANT))
        with pytest.raises(AgencoveryError) as caught:
            ask("turn-2", 80_000)
        assert caught.value.code == ErrorCode.BUDGET_EXCEEDED
        assert len(calls) == 1
        assert len(env.store.read_events(env.run_id, tenant=TENANT)) == before
        assert runner.headroom() == 100_000 - 30_000

    def test_store_refuses_budget_when_precheck_is_bypassed(self) -> None:
        # Sample: Stale headroom allows 60000. The store holds 60000. It says BUDGET_EXCEEDED.
        env = make_env(cap=100_000)
        env.claim()
        runner, calls = runner_for(env), []
        env.intent("other", EffectClass.MODEL_CALL, reserve=60_000)
        runner.headroom = lambda: 1_000_000  # type: ignore[method-assign]
        with pytest.raises(AgencoveryError) as caught:
            runner.run_effect(
                step="turn-1",
                safety_class=EffectClass.MODEL_CALL,
                request={"p": 1},
                call=lambda key: calls.append(key) or EffectResult({}),
                reserve_micro_usd=60_000,
            )
        assert caught.value.code == ErrorCode.BUDGET_EXCEEDED
        assert calls == []

    def test_failed_call_writes_error_receipt_and_retry_is_attempt_2(self) -> None:
        # Sample: The broker call for lot 1 raises. Receipt ERROR. Run again. Attempt 2 is OK.
        env = make_env()
        env.claim()
        runner = runner_for(env)

        def broken(key: str) -> EffectResult:
            raise TimeoutError("broker")

        with pytest.raises(TimeoutError):
            runner.run_effect(
                step="lot-1",
                safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
                request={"lot": 1},
                call=broken,
            )
        first = env.store.read_effects(env.run_id, tenant=TENANT)
        assert (first[0].outcome, first[0].attempt) == (Outcome.ERROR, 1)
        found = runner.run_effect(
            step="lot-1",
            safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
            request={"lot": 1},
            call=lambda key: EffectResult({"booking": "B-77"}),
        )
        assert found.attempt == 2
        states = env.store.read_effects(env.run_id, tenant=TENANT)
        assert [r.state for r in states] == [EffectState.RECEIPTED] * 2

    def test_float_in_result_writes_error_receipt_with_charge(self) -> None:
        # Sample: A model reply holds 1.5. The charge 20000 stays. Receipt ERROR. Raise the error.
        env = make_env()
        env.claim()
        with pytest.raises(AgencoveryError) as caught:
            runner_for(env).run_effect(
                step="turn-1",
                safety_class=EffectClass.MODEL_CALL,
                request={"p": 1},
                call=lambda key: EffectResult({"score": 1.5}, 20_000),
                reserve_micro_usd=40_000,
            )
        assert caught.value.code == ErrorCode.FLOAT_IN_HASHED_BODY
        record = env.store.read_effects(env.run_id, tenant=TENANT)[0]
        assert (record.outcome, record.charged_micro_usd) == (Outcome.ERROR, 20_000)

    def test_call_with_wrong_result_type_writes_error_receipt(self) -> None:
        # Sample: The broker call returns the number 5. Receipt ERROR. Raise BAD_ARGUMENT.
        env = make_env()
        env.claim()
        with pytest.raises(AgencoveryError) as caught:
            runner_for(env).run_effect(
                step="lot-1",
                safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
                request={"lot": 1},
                call=lambda key: 5,  # type: ignore[arg-type,return-value]
            )
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert env.store.read_effects(env.run_id, tenant=TENANT)[0].outcome == Outcome.ERROR

    def test_local_write_with_receipt_runs_again_with_no_new_event(self) -> None:
        # Sample: W1 wrote booking.md with a receipt. W2 restores C1 and runs the write again.
        env = make_env()
        env.claim("W1")
        calls: list[str] = []

        def write(key: str) -> EffectResult:
            calls.append(key)
            return EffectResult({"file": "booking.md"})

        def run(runner: EffectRunner) -> Any:
            return runner.run_effect(
                step="write-1",
                safety_class=EffectClass.LOCAL_WRITE,
                request={"file": "booking.md"},
                call=write,
            )

        run(runner_for(env))
        second = resumed_runner(env)
        before = len(env.store.read_events(env.run_id, tenant=TENANT))
        found = run(second)
        assert len(calls) == 2 and found.memo_hit
        assert len(env.store.read_events(env.run_id, tenant=TENANT)) == before

    def test_store_unavailable_on_receipt_is_retried(self) -> None:
        # Sample: The store fails once at the receipt of lot 1. The retry writes one receipt.
        env = make_env()
        env.claim()
        flaky = Flaky(env.store)
        flaky.fail["write_receipt"] = [ErrorCode.STORE_UNAVAILABLE]
        calls: list[str] = []
        book(runner_for(env, flaky), 1, calls, "lot-1")
        receipts = [
            e
            for e in env.store.read_events(env.run_id, tenant=TENANT)
            if e.kind == "EFFECT_RECEIPT"
        ]
        assert len(receipts) == 1 and len(calls) == 1

    def test_already_recorded_intent_returns_the_recorded_result(self) -> None:
        # Sample: Another process of this generation recorded lot 1. Intent says ALREADY_RECORDED.
        env = make_env()
        env.claim()
        calls: list[str] = []
        book(runner_for(env), 1, calls, "lot-1")
        late = runner_for(env)
        found = book(late, 1, calls, "lot-1")
        assert found.memo_hit and len(calls) == 1


class TestDivergence:
    def seed(self, later: EffectClass) -> Env:
        # Sample: W1 reads rule R-7 (request A) and then runs a later effect. W1 crashes.
        env = make_env()
        env.claim("W1")
        runner = runner_for(env)
        runner.run_effect(
            step="rule",
            safety_class=EffectClass.PURE_READ,
            request={"doc": "R-7", "rev": 1},
            call=lambda key: EffectResult({"text": "limit 100 shares"}),
        )
        runner.run_effect(
            step="order",
            safety_class=later,
            request={"order": "B-77", "shares": 100},
            call=lambda key: EffectResult({"booking": "B-77"}),
        )
        return env

    def test_divergent_request_before_a_booking_needs_review(self) -> None:
        # Sample: Rule R-7 changes to rev 2 after the crash. A booking follows. SEGMENT_DIVERGED.
        env = self.seed(EffectClass.EXTERNAL_IDEMPOTENT)
        second = resumed_runner(env)
        with pytest.raises(AgencoveryError) as caught:
            second.run_effect(
                step="rule",
                safety_class=EffectClass.PURE_READ,
                request={"doc": "R-7", "rev": 2},
                call=lambda key: EffectResult({"text": "limit 50 shares"}),
            )
        assert caught.value.code == ErrorCode.SEGMENT_DIVERGED
        view = env.store.get_run(env.run_id, tenant=TENANT)
        assert view.state == RunState.NEEDS_REVIEW
        assert view.wait_code == ErrorCode.SEGMENT_DIVERGED

    def test_divergent_request_before_reads_only_supersedes_and_goes_live(self) -> None:
        # Sample: Rule R-7 changes. Only a read follows. Later receipts are superseded. Run live.
        env = self.seed(EffectClass.PURE_READ)
        second = resumed_runner(env)
        calls: list[str] = []
        found = second.run_effect(
            step="rule",
            safety_class=EffectClass.PURE_READ,
            request={"doc": "R-7", "rev": 2},
            call=lambda key: calls.append(key) or EffectResult({"text": "limit 50 shares"}),
        )
        assert not found.memo_hit and len(calls) == 1
        view = fold(env.run_id, env.store.read_events(env.run_id, tenant=TENANT))
        old = {env.key("rule"), env.key("order")}
        assert view.superseded == old
        assert found.effect_key not in old
        later = second.run_effect(
            step="order",
            safety_class=EffectClass.PURE_READ,
            request={"order": "B-77", "shares": 100},
            call=lambda key: calls.append(key) or EffectResult({"x": 1}),
        )
        assert not later.memo_hit and len(calls) == 2
        assert env.state() == RunState.RECOVERING.value

    def test_continue_decision_allows_the_divergent_replay(self) -> None:
        # Sample: Operator O-7 says CONTINUE after SEGMENT_DIVERGED. The next resume supersedes.
        env = self.seed(EffectClass.EXTERNAL_IDEMPOTENT)
        first = resumed_runner(env)
        with pytest.raises(AgencoveryError):
            first.run_effect(
                step="rule",
                safety_class=EffectClass.PURE_READ,
                request={"doc": "R-7", "rev": 2},
                call=lambda key: EffectResult({}),
            )
        from agencovery.model import Decision

        env.store.resolve_review(
            env.run_id,
            tenant=TENANT,
            effect_key=env.key("rule"),
            decision=Decision.CONTINUE,
            actor="O-7",
            evidence_digest=None,
        )
        env.clock.advance(0)
        env.claim("W3")
        events = env.store.read_events(env.run_id, tenant=TENANT)
        lease = LeaseKeeper(env.store, tenant=TENANT, run_id=env.run_id, generation=env.generation)
        third = EffectRunner(lease, fold(env.run_id, events))
        found = third.run_effect(
            step="rule",
            safety_class=EffectClass.PURE_READ,
            request={"doc": "R-7", "rev": 2},
            call=lambda key: EffectResult({"text": "limit 50 shares"}),
        )
        assert not found.memo_hit
