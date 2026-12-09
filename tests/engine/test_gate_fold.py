from dataclasses import replace

import pytest
from engine_support import TENANT, make_env

from agencovery.engine.fold import check_chain, fold
from agencovery.engine.gate import GateView, check_decision
from agencovery.model import AgencoveryError, ErrorCode, Event, digest_of, event_digest

D1 = digest_of({"sell": "B-77", "shares": 100})
D2 = digest_of({"sell": "B-77", "shares": 200})


def extend(events: list[Event], kind: str, body: dict[str, str]) -> list[Event]:
    # Sample: Add GATE_OPENED for G-1 after event 3. Get 4 events with a valid chain.
    last = events[-1]
    fields = {
        "run_id": last.run_id,
        "seq": last.seq + 1,
        "generation": last.generation,
        "kind": kind,
        "at": last.at,
        "effect_key": None,
        "attempt": None,
        "body": body,
        "payload_digest": None,
        "prev_digest": last.digest,
    }
    return [*events, Event(v=last.v, digest=event_digest(**fields), **fields)]


def base_events() -> tuple[str, list[Event]]:
    env = make_env()
    env.claim()
    return env.run_id, env.store.read_events(env.run_id, tenant=TENANT)


class TestGateFold:
    def test_open_gate_shows_in_fold(self) -> None:
        # Sample: Open gate G-1 for digest D1. Fold. Get 1 open gate with digest D1.
        run_id, events = base_events()
        events = extend(events, "GATE_OPENED", {"gate_id": "G-1", "proposal_digest": D1})
        view = fold(run_id, events)
        assert view.open_gates == [GateView("G-1", D1)]
        check_chain(run_id, events)

    def test_decided_gate_is_closed(self) -> None:
        # Sample: Open G-1, then decide it with approve by U-7. Fold. Get 0 open gates.
        run_id, events = base_events()
        events = extend(events, "GATE_OPENED", {"gate_id": "G-1", "proposal_digest": D1})
        body = {"gate_id": "G-1", "proposal_digest": D1, "decision": "APPROVE", "actor": "U-7"}
        view = fold(run_id, extend(events, "GATE_DECIDED", body))
        assert view.open_gates == []
        assert view.gates["G-1"].decision == "APPROVE"

    def test_decision_for_other_digest_is_refused(self) -> None:
        # Sample: G-1 holds D1. Send D2. Raise BAD_ARGUMENT. The gate stays open.
        run_id, events = base_events()
        view = fold(
            run_id, extend(events, "GATE_OPENED", {"gate_id": "G-1", "proposal_digest": D1})
        )
        with pytest.raises(AgencoveryError) as caught:
            check_decision(view.gates.get("G-1"), "G-1", D2)
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert len(view.open_gates) == 1

    def test_second_decision_is_refused(self) -> None:
        # Sample: G-1 is decided. Decide it again with D1. Raise ALREADY_RECORDED.
        gate = replace(GateView("G-1", D1), decided=True, decision="APPROVE")
        with pytest.raises(AgencoveryError) as caught:
            check_decision(gate, "G-1", D1)
        assert caught.value.code == ErrorCode.ALREADY_RECORDED


class TestTimerFold:
    def test_timer_fires_once_in_fold(self) -> None:
        # Sample: Set T-1. Log TIMER_FIRED two times. Fold. Get 0 pending timers, 1 fired.
        run_id, events = base_events()
        at = "2026-12-07T09:00:00.000000Z"
        events = extend(events, "TIMER_SET", {"timer_id": "T-1", "fire_at": at})
        assert len(fold(run_id, events).pending_timers) == 1
        events = extend(events, "TIMER_FIRED", {"timer_id": "T-1"})
        events = extend(events, "TIMER_FIRED", {"timer_id": "T-1"})
        view = fold(run_id, events)
        assert view.pending_timers == []
        assert view.timers["T-1"].fired

    def test_old_run_folds_with_no_gates(self) -> None:
        # Sample: Fold a phase 1 run with no gate events. Get no gates and no timers.
        run_id, events = base_events()
        view = fold(run_id, events)
        assert view.gates == {} and view.timers == {}
