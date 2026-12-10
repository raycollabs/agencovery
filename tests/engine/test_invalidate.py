from pathlib import Path

import pytest
from engine_support import TENANT
from test_checkpoint import build, effect

from agencovery.engine.invalidate import (
    invalidate_rule,
    read_decisions,
    record_decision,
    require_fresh,
)
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, EventKind


class TestInvalidation:
    def test_rule_update_marks_dependents_stale_and_recomputes_on_read(self, work: Path) -> None:
        # Sample: D-1 uses DR-7 v2. Publish v3. D-1 reads stale. D-1 on v3 reads fresh.
        env, runner, _, _ = build(work)
        record_decision(runner.lease, "D-1", "DR-7", 2)
        assert invalidate_rule(runner.lease, "DR-7", 3) == ["D-1"]
        events = env.store.read_events(env.run_id, tenant=TENANT)
        first = read_decisions(events)[0]
        assert first.stale
        with pytest.raises(AgencoveryError) as caught:
            require_fresh(first)
        assert caught.value.code == ErrorCode.STALE_DECISION
        record_decision(runner.lease, "D-1", "DR-7", 3)
        events = env.store.read_events(env.run_id, tenant=TENANT)
        assert not read_decisions(events)[0].stale

    def test_stale_decision_with_external_effect_goes_to_review(self, work: Path) -> None:
        # Sample: D-2 booked lot-2 on DR-7 v2. Publish v3. The run state is NEEDS_REVIEW.
        env, runner, cp, _ = build(work)
        effect(runner, "lot-2", EffectClass.EXTERNAL_IDEMPOTENT, cp)
        record_decision(runner.lease, "D-2", "DR-7", 2, (env.key("lot-2"),))
        invalidate_rule(runner.lease, "DR-7", 3)
        assert env.state() == "NEEDS_REVIEW"

    def test_invalidation_is_idempotent(self, work: Path) -> None:
        # Sample: Publish DR-7 v3 two times. One DERIVED_INVALIDATED event for D-1.
        env, runner, _, _ = build(work)
        record_decision(runner.lease, "D-1", "DR-7", 2)
        assert invalidate_rule(runner.lease, "DR-7", 3) == ["D-1"]
        assert invalidate_rule(runner.lease, "DR-7", 3) == []
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds.count(EventKind.DERIVED_INVALIDATED.value) == 1
