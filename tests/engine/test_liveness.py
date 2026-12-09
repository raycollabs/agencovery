from engine_support import TENANT, make_env

from agencovery.engine.liveness import check_liveness
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, EventKind, RunState

WINDOW = 300


class TestLiveness:
    def test_run_without_receipts_is_marked_hung(self) -> None:
        # Sample: W1 writes the intent of lot-1. No receipt in 400 s. Run is NEEDS_REVIEW.
        env = make_env()
        env.claim("W1", lease=1000)
        env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        env.clock.advance(400)
        seen: list[tuple[str, str]] = []
        report = check_liveness(
            env.store,
            [(TENANT, env.run_id)],
            now=env.clock(),
            window_seconds=WINDOW,
            hint=lambda tenant, run_id: seen.append((tenant, run_id)),
        )
        assert report.hung == [(TENANT, env.run_id)]
        assert env.state() == RunState.NEEDS_REVIEW.value
        assert seen == [(TENANT, env.run_id)]
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds[-2:] == [EventKind.NOTE.value, EventKind.NEEDS_REVIEW.value]

    def test_recent_receipt_keeps_the_run_running(self) -> None:
        # Sample: Lot-1 gets its receipt 100 s ago. Window is 300 s. Run stays RUNNING.
        env = make_env()
        env.claim("W1", lease=1000)
        key = env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        env.clock.advance(300)
        env.receipt(key)
        env.clock.advance(100)
        report = check_liveness(
            env.store, [(TENANT, env.run_id)], now=env.clock(), window_seconds=WINDOW
        )
        assert report.hung == []
        assert env.state() == RunState.RUNNING.value

    def test_waiting_run_is_not_hung(self) -> None:
        # Sample: Run waits for timer T-1 for 2 hours. The check skips it. State stays WAITING.
        env = make_env()
        env.claim("W1", lease=1000)
        env.receipt(env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT))
        env.store.set_timer(
            env.run_id,
            env.generation,
            tenant=TENANT,
            timer_id="T-1",
            fire_at="2026-12-04T13:00:00.000000Z",
        )
        env.clock.advance(7200)
        report = check_liveness(
            env.store, [(TENANT, env.run_id)], now=env.clock(), window_seconds=WINDOW
        )
        assert report.skipped == [(TENANT, env.run_id)]
        assert env.state() == RunState.WAITING.value

    def test_run_with_no_effect_is_listed_but_not_marked(self) -> None:
        # Sample: W1 claims B-77 and writes no intent. 400 s pass. Report it. State stays RUNNING.
        env = make_env()
        env.claim("W1", lease=1000)
        env.clock.advance(400)
        report = check_liveness(
            env.store, [(TENANT, env.run_id)], now=env.clock(), window_seconds=WINDOW
        )
        assert report.unmarked == [(TENANT, env.run_id)]
        assert env.state() == RunState.RUNNING.value

    def test_failing_hint_does_not_undo_the_mark(self) -> None:
        # Sample: The hint raises ValueError after the mark. The run stays NEEDS_REVIEW.
        env = make_env()
        env.claim("W1", lease=1000)
        env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        env.clock.advance(400)

        def broken(tenant: str, run_id: str) -> None:
            raise ValueError("listener down")

        report = check_liveness(
            env.store, [(TENANT, env.run_id)], now=env.clock(), window_seconds=WINDOW, hint=broken
        )
        assert report.hung == [(TENANT, env.run_id)]
        assert env.state() == RunState.NEEDS_REVIEW.value

    def test_zero_window_is_refused(self) -> None:
        # Sample: Call the check with window 0. It raises BAD_ARGUMENT. No run changes.
        env = make_env()
        try:
            check_liveness(env.store, [], now=env.clock(), window_seconds=0)
        except AgencoveryError as error:
            assert error.code == ErrorCode.BAD_ARGUMENT
        else:
            raise AssertionError("no error")
