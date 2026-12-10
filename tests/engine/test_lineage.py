from datetime import UTC, datetime, timedelta

import pytest
from engine_support import TENANT, Env, make_env

from agencovery.engine.invalidate import record_decision
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.lineage import decision_rule_version_at, known_as_of, record_fact
from agencovery.model import AgencoveryError, ErrorCode


def long_lease() -> tuple[Env, LeaseKeeper]:
    # Sample: Claim R-TRADE-0042 for 24 hours. The test moves the clock by 2 hours. The lease holds.
    env = make_env()
    env.claim(lease=86400)
    keeper = LeaseKeeper(
        env.store,
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        lease_seconds=86400,
        sleep=lambda _s: None,
    )
    return env, keeper


def at(hour: int, minute: int = 0) -> datetime:
    # Sample: Hour 10 and minute 30 give 2026-12-04 10:30 UTC.
    return datetime(2026, 12, 4, hour, minute, 0, tzinfo=UTC)


class TestLineage:
    def test_lineage_answers_what_was_known_at_time(self) -> None:
        # Sample: D-1 used DR-7 v2 at 10:00 and v3 at 11:00. Ask 10:30: v2. Ask 11:30: v3.
        env, lease = long_lease()
        record_decision(lease, "D-1", "DR-7", 2)
        env.clock.advance(3600)
        record_decision(lease, "D-1", "DR-7", 3)
        events = env.store.read_events(env.run_id, tenant=TENANT)
        assert decision_rule_version_at(events, "D-1", at(10, 30)) == 2
        assert decision_rule_version_at(events, "D-1", at(11, 30)) == 3
        with pytest.raises(AgencoveryError) as caught:
            decision_rule_version_at(events, "D-1", at(9, 0))
        assert caught.value.code == ErrorCode.NOT_FOUND

    def test_late_correction_keeps_both_times(self) -> None:
        # Sample: At 12:00 record DR-7 v3 for 09:00. Event 09:30 sees it. Record 11:00 does not.
        env, lease = long_lease()
        record_fact(lease, "DR-7", "v2", at(8, 0))
        env.clock.advance(2 * 3600)
        record_fact(lease, "DR-7", "v3", at(9, 0))
        events = env.store.read_events(env.run_id, tenant=TENANT)
        late = known_as_of(events, "DR-7", event_time=at(9, 30))
        assert late is not None and late.value == "v3"
        assert late.event_time == at(9, 0) and late.record_time > late.event_time + timedelta(
            hours=1
        )
        early = known_as_of(events, "DR-7", event_time=at(9, 30), record_time=at(11, 0))
        assert early is not None and early.value == "v2"
        assert known_as_of(events, "DR-7", event_time=at(7, 0)) is None
