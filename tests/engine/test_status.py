from datetime import timedelta

import pytest
from engine_support import TENANT, make_env

from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.progress import record_progress
from agencovery.engine.status import CRASHED, DONE, WORKING, check_recoverable, describe_run
from agencovery.model import AgencoveryError, ErrorCode, RunState


class TestStatus:
    def test_live_lease_is_working(self) -> None:
        # Sample: W1 claims for 30 s. At 10 s the run is WORKING and not recoverable.
        env = make_env()
        env.claim()
        env.clock.advance(10)
        status = describe_run(env.store, TENANT, env.run_id, env.clock())
        assert status.health == WORKING
        with pytest.raises(AgencoveryError) as caught:
            check_recoverable(status)
        assert caught.value.code == ErrorCode.RUN_NOT_RECOVERABLE

    def test_expired_lease_is_crashed_with_progress(self) -> None:
        # Sample: W1 writes "5 of 10" then stops. At 40 s the run is CRASHED at 50 percent.
        env = make_env()
        env.claim()
        lease = LeaseKeeper(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            generation=env.generation,
            lease_seconds=30,
            sleep=lambda _s: None,
        )
        record_progress(lease, 5, 10)
        env.clock.advance(40)
        status = describe_run(env.store, TENANT, env.run_id, env.clock())
        assert status.health == CRASHED
        assert status.progress is not None
        assert status.progress.percent == 50
        check_recoverable(status)

    def test_succeeded_is_done(self) -> None:
        # Sample: W1 ends the run as SUCCEEDED. The health is DONE. Recover raises an error.
        env = make_env()
        env.claim()
        env.store.end(
            env.run_id, env.generation, tenant=TENANT, state=RunState.SUCCEEDED, code=None
        )
        status = describe_run(env.store, TENANT, env.run_id, env.clock() + timedelta(seconds=1))
        assert status.health == DONE
        with pytest.raises(AgencoveryError):
            check_recoverable(status)
