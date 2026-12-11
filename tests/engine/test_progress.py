from engine_support import TENANT, Env, make_env

from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.progress import progress_of, record_progress


def keeper() -> tuple[Env, LeaseKeeper]:
    # Sample: Claim R-TRADE-0042 for 30 s. Make a keeper for generation 1.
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
    return env, lease


class TestProgress:
    def test_percent_from_facts(self) -> None:
        # Sample: Write "3 of 10". Read 3, 10 and 30 percent.
        env, lease = keeper()
        record_progress(lease, 3, 10)
        found = progress_of(env.store.read_events(env.run_id, tenant=TENANT))
        assert found is not None
        assert (found.done, found.total, found.percent) == (3, 10, 30)

    def test_no_fact_gives_unknown(self) -> None:
        # Sample: The run has events and no progress note. Read None.
        env, _lease = keeper()
        assert progress_of(env.store.read_events(env.run_id, tenant=TENANT)) is None

    def test_last_fact_wins(self) -> None:
        # Sample: Write "2 of 10" then "5 of 10". Read 50 percent.
        env, lease = keeper()
        record_progress(lease, 2, 10)
        record_progress(lease, 5, 10)
        found = progress_of(env.store.read_events(env.run_id, tenant=TENANT))
        assert found is not None
        assert found.percent == 50
