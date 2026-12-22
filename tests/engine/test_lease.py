import time

import pytest
from engine_support import REV, TENANT, Env, Flaky, make_env

from agencovery.engine.lease import LeaseKeeper
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, digest_of


def keeper(env: Env, store: object | None = None, **kwargs: object) -> LeaseKeeper:
    return LeaseKeeper(
        store or env.store,  # type: ignore[arg-type]
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
        **kwargs,  # type: ignore[arg-type]
    )


class TestLease:
    def test_heartbeat_moves_the_lease(self) -> None:
        # Sample: Claim for 30 s at 10:00:00. Beat at 10:00:10. Lease ends 10:00:40.
        env = make_env()
        env.claim()
        env.clock.advance(10)
        assert keeper(env).heartbeat_once() is True
        view = env.store.get_run(env.run_id, tenant=TENANT)
        assert view.lease_until == "2026-12-04T10:00:40.000000Z"

    def test_takeover_sets_lost_flag_and_next_call_raises(self) -> None:
        # Sample: W1 holds generation 1. The lease ends. W2 claims. W1 beats. Lost. Check raises.
        env = make_env()
        env.claim("W1")
        mine = keeper(env)
        env.clock.advance(31)
        assert env.store.claim(tenant=TENANT, worker="W2", code_revisions=[REV]) is not None
        assert mine.heartbeat_once() is False
        assert mine.lost
        with pytest.raises(AgencoveryError) as caught:
            mine.check()
        assert caught.value.code == ErrorCode.STALE_GENERATION

    def test_stale_worker_cannot_write_intent(self) -> None:
        # Sample: W1 is fenced. W1 writes an intent for lot 1. The call raises. The log is equal.
        env = make_env()
        env.claim("W1")
        mine = keeper(env)
        env.clock.advance(31)
        env.store.claim(tenant=TENANT, worker="W2", code_revisions=[REV])
        before = len(env.store.read_events(env.run_id, tenant=TENANT))
        with pytest.raises(AgencoveryError) as caught:
            mine.call(
                env.store.write_intent,
                env.run_id,
                env.generation,
                tenant=TENANT,
                effect_key=env.key("lot-1"),
                attempt=1,
                safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
                request_digest=digest_of({"lot": 1}),
                request_payload_digest=None,
                reserve_micro_usd=0,
            )
        assert caught.value.code == ErrorCode.STALE_GENERATION
        assert mine.lost
        assert len(env.store.read_events(env.run_id, tenant=TENANT)) == before
        with pytest.raises(AgencoveryError):
            mine.call(env.store.get_run, env.run_id, tenant=TENANT)

    def test_store_unavailable_is_retried_for_an_idempotent_call(self) -> None:
        # Sample: The store says STORE_UNAVAILABLE once for get_run. The second try returns.
        env = make_env()
        env.claim()
        flaky = Flaky(env.store)
        flaky.fail["get_run"] = [ErrorCode.STORE_UNAVAILABLE]
        view = keeper(env, flaky).call(flaky.get_run, env.run_id, tenant=TENANT)
        assert view.run_id == env.run_id
        assert flaky.calls["get_run"] == 2

    def test_store_unavailable_beyond_retries_raises_and_keeps_lease(self) -> None:
        # Sample: The store fails 3 times. The call raises STORE_UNAVAILABLE. The flag stays clear.
        env = make_env()
        env.claim()
        flaky = Flaky(env.store)
        flaky.fail["get_run"] = [ErrorCode.STORE_UNAVAILABLE] * 3
        mine = keeper(env, flaky)
        with pytest.raises(AgencoveryError) as caught:
            mine.call(flaky.get_run, env.run_id, tenant=TENANT)
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert not mine.lost

    def test_lease_is_lost_when_store_stays_down_for_a_lease_time(self) -> None:
        # Sample: Beats fail with STORE_UNAVAILABLE for 31 s of worker time. The flag turns on.
        env = make_env()
        env.claim()
        flaky = Flaky(env.store)
        flaky.fail["heartbeat"] = [ErrorCode.STORE_UNAVAILABLE] * 2
        ticks = iter([0.0, 5.0, 31.0])
        mine = LeaseKeeper(
            flaky,  # type: ignore[arg-type]
            tenant=TENANT,
            run_id=env.run_id,
            generation=env.generation,
            monotonic=lambda: next(ticks),
        )
        assert mine.heartbeat_once() is False
        assert not mine.lost
        assert mine.heartbeat_once() is False
        assert mine.lost

    def test_thread_beats_and_stops_cleanly(self) -> None:
        # Sample: Start the thread with a 10 ms beat. Wait for 2 beats. Stop. The thread is joined.
        env = make_env()
        env.claim()
        flaky = Flaky(env.store)
        mine = keeper(env, flaky, interval=0.01)
        mine.start()
        mine.start()
        deadline = time.monotonic() + 5
        while flaky.calls.get("heartbeat", 0) < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        mine.stop()
        mine.stop()
        assert flaky.calls["heartbeat"] >= 2
        assert mine._thread is None

    def test_thread_sets_lost_flag_after_takeover(self) -> None:
        # Sample: W2 takes the run. The thread of W1 beats once. The lost flag turns on. It ends.
        env = make_env()
        env.claim("W1")
        mine = keeper(env, interval=0.01)
        env.clock.advance(31)
        env.store.claim(tenant=TENANT, worker="W2", code_revisions=[REV])
        with mine:
            deadline = time.monotonic() + 5
            while not mine.lost and time.monotonic() < deadline:
                time.sleep(0.005)
        assert mine.lost

    def test_defaults_and_retry_sleep_schedule_and_non_error_beat(self) -> None:
        # Sample: Default keeper uses 30 s lease, 10 s interval, 2 retries. Sleep waits 0.05, 0.10.
        env = make_env()
        env.claim()
        defaults = LeaseKeeper(env.store, tenant=TENANT, run_id=env.run_id, generation=1)
        assert (defaults.lease_seconds, defaults.interval, defaults.retries) == (30, 10.0, 2)
        assert not defaults.lost

        waits: list[float] = []
        flaky = Flaky(env.store)
        flaky.fail["get_run"] = [ErrorCode.STORE_UNAVAILABLE, ErrorCode.STORE_UNAVAILABLE]
        retried = LeaseKeeper(
            flaky,  # type: ignore[arg-type]
            tenant=TENANT,
            run_id=env.run_id,
            generation=env.generation,
            sleep=waits.append,
        )
        assert retried.call(flaky.get_run, env.run_id, tenant=TENANT).run_id == env.run_id
        assert waits == [0.05, 0.10]

        class Broken:
            def heartbeat(self, *_a: object, **_kw: object) -> None:
                raise RuntimeError("boom")

        broken = LeaseKeeper(
            Broken(),  # type: ignore[arg-type]
            tenant=TENANT,
            run_id=env.run_id,
            generation=1,
        )
        assert broken.heartbeat_once() is False and broken.lost
        flaky.calls["heartbeat"] = 0
        retried.mark_lost()
        assert retried.heartbeat_once() is False and flaky.calls["heartbeat"] == 0
