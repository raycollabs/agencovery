from datetime import timedelta

import pytest
from engine_support import REV, TENANT, make_env

from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.recovery import recover
from agencovery.engine.sweep import sweep
from agencovery.engine.waits import (
    decide_gate,
    fire_due,
    open_gate,
    proposal_digest_of,
    read_waits,
    set_timer,
)
from agencovery.model import AgencoveryError, ErrorCode, EventKind, RunState

PROPOSAL = {"sell": "B-77", "shares": 100}
OTHER = {"sell": "B-77", "shares": 200}


def lease_of(env: object) -> LeaseKeeper:
    # Sample: Claim R-TRADE-0042 as W1. Get a keeper for generation 1.
    env.claim()  # type: ignore[attr-defined]
    return LeaseKeeper(
        env.store,  # type: ignore[attr-defined]
        tenant=TENANT,
        run_id=env.run_id,  # type: ignore[attr-defined]
        generation=env.generation,  # type: ignore[attr-defined]
    )


class TestWaits:
    def test_digest_ignores_key_order(self) -> None:
        # Sample: Digest the proposal with keys in two orders. Get one digest.
        assert proposal_digest_of({"shares": 100, "sell": "B-77"}) == proposal_digest_of(PROPOSAL)

    def test_open_gate_waits_and_releases_the_lease(self) -> None:
        # Sample: Open G-1 for B-77. State WAITING. The next lease call raises STALE_GENERATION.
        env = make_env()
        lease = lease_of(env)
        open_gate(lease, "G-1", PROPOSAL)
        assert env.state() == "WAITING"
        with pytest.raises(AgencoveryError) as caught:
            lease.check()
        assert caught.value.code == ErrorCode.STALE_GENERATION

    def test_decide_moves_the_run_to_pending_and_repeat_returns_first_event(self) -> None:
        # Sample: U-7 approves G-1 two times. One GATE_DECIDED event. State PENDING.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        args = {"tenant": TENANT, "gate_id": "G-1", "proposal": PROPOSAL, "actor": "U-7"}
        first = decide_gate(env.store, env.run_id, decision="APPROVE", **args)
        second = decide_gate(env.store, env.run_id, decision="APPROVE", **args)
        assert first.seq == second.seq
        assert env.state() == "PENDING"
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds.count("GATE_DECIDED") == 1

    def test_other_proposal_is_refused_and_run_stays_waiting(self) -> None:
        # Sample: G-1 holds 100 shares. Approve 200 shares. BAD_ARGUMENT. State WAITING.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        with pytest.raises(AgencoveryError) as caught:
            decide_gate(
                env.store,
                env.run_id,
                tenant=TENANT,
                gate_id="G-1",
                proposal=OTHER,
                decision="APPROVE",
                actor="U-7",
            )
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert env.state() == "WAITING"

    def test_other_decision_after_a_decision_is_refused(self) -> None:
        # Sample: U-7 approves G-1. U-8 rejects G-1. Raise ALREADY_RECORDED.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        args = {"tenant": TENANT, "gate_id": "G-1", "proposal": PROPOSAL}
        decide_gate(env.store, env.run_id, decision="APPROVE", actor="U-7", **args)
        with pytest.raises(AgencoveryError) as caught:
            decide_gate(env.store, env.run_id, decision="REJECT", actor="U-8", **args)
        assert caught.value.code == ErrorCode.ALREADY_RECORDED

    def test_timer_fires_one_time(self) -> None:
        # Sample: Set T-1 for 09:00. Fire at 09:01. Get (run, T-1). Fire again. Get nothing.
        env = make_env()
        lease = lease_of(env)
        set_timer(lease, "T-1", env.clock.now + timedelta(seconds=60))
        assert env.state() == "WAITING"
        assert fire_due(env.store, now=env.clock.now).fired == []
        env.clock.advance(61)
        assert fire_due(env.store).fired == [(env.run_id, "T-1")]
        assert fire_due(env.store).fired == []
        assert env.state() == "PENDING"
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds.count("TIMER_FIRED") == 1

    def test_gate_expires_with_no_decision(self) -> None:
        # Sample: Open G-1 that ends in 60 s. Wait 61 s. The run is EXPIRED. Decide: refused.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL, expires_at=env.clock.now + timedelta(seconds=60))
        env.clock.advance(61)
        report = fire_due(env.store)
        assert report.expired == [(env.run_id, "G-1")]
        assert env.state() == "EXPIRED"
        with pytest.raises(AgencoveryError):
            decide_gate(
                env.store,
                env.run_id,
                tenant=TENANT,
                gate_id="G-1",
                proposal=PROPOSAL,
                decision="APPROVE",
                actor="U-7",
            )

    def test_gate_with_no_expiry_never_expires(self) -> None:
        # Sample: Open G-1 with no time. Wait 1 day. The run stays WAITING.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        env.clock.advance(86400)
        assert fire_due(env.store).expired == []
        assert env.state() == "WAITING"


class TestWaitRecovery:
    def test_claim_and_sweep_leave_a_waiting_run_alone(self) -> None:
        # Sample: R-TRADE-0042 waits for G-1. Claim and sweep after 1 day. State WAITING.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        env.clock.advance(86400)
        assert (
            env.store.claim(tenant=TENANT, worker="W2", code_revisions=[REV], lease_seconds=30)
            is None
        )
        assert sweep(env.store, now=env.clock.now, tenant=TENANT).expired_runs == []
        assert env.state() == "WAITING"
        assert [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)].count(
            EventKind.LEASE_EXPIRED.value
        ) == 0

    def test_decided_run_is_claimed_and_the_decision_is_readable(self) -> None:
        # Sample: U-7 approves G-1. W2 recovers the run. State RUNNING. Decision APPROVE by U-7.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        decide_gate(
            env.store,
            env.run_id,
            tenant=TENANT,
            gate_id="G-1",
            proposal=PROPOSAL,
            decision="APPROVE",
            actor="U-7",
        )
        result = recover(env.store, tenant=TENANT, worker="W2", code_revisions=[REV])
        assert result is not None and result.run.state == RunState.RUNNING
        gates, _ = read_waits(env.store, env.run_id, tenant=TENANT)
        assert gates["G-1"].decision == "APPROVE" and gates["G-1"].actor == "U-7"

    def test_fired_timer_run_is_claimed_and_the_timer_is_marked_fired(self) -> None:
        # Sample: T-1 fires. W2 recovers the run. State RUNNING. T-1 is fired.
        env = make_env()
        set_timer(lease_of(env), "T-1", env.clock.now + timedelta(seconds=60))
        env.clock.advance(61)
        fire_due(env.store)
        result = recover(env.store, tenant=TENANT, worker="W2", code_revisions=[REV])
        assert result is not None and result.run.state == RunState.RUNNING
        _, timers = read_waits(env.store, env.run_id, tenant=TENANT)
        assert timers["T-1"].fired

    def test_open_intent_blocks_a_gate(self) -> None:
        # Sample: Lot 1 of B-77 has an open intent. Open G-1. Raise OPEN_INTENT. State RUNNING.
        from agencovery.model import EffectClass

        env = make_env()
        lease = lease_of(env)
        env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        with pytest.raises(AgencoveryError) as caught:
            open_gate(lease, "G-1", PROPOSAL)
        assert caught.value.code == ErrorCode.OPEN_INTENT
        assert env.state() == "RUNNING"

    def test_cancel_ends_a_waiting_run(self) -> None:
        # Sample: R-TRADE-0042 waits for G-1. Cancel it. State CANCELLED.
        env = make_env()
        open_gate(lease_of(env), "G-1", PROPOSAL)
        env.store.request_cancel(env.run_id, tenant=TENANT, actor="U-ANA")
        assert env.state() == "CANCELLED"
