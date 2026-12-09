from datetime import UTC, datetime
from typing import Any

from agencovery.model import AgencoveryError, EffectState, ErrorCode, Event, EventKind, RunState
from agencovery.model.digest import parse_rfc3339
from agencovery.store.memory import _count, _digest, _name, _stored, _time
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import (
    build_event,
    commit_event,
    event_of,
    fence,
    get_run_row,
    save_run,
    set_state,
)
from agencovery.store.postgres.lifecycle import finish_run, load_effects

WAIT_KINDS = (EventKind.GATE_OPENED.value, EventKind.TIMER_SET.value)


def gate_events(tx: Tx, run_id: str, gate_id: str) -> tuple[Event | None, Event | None]:
    # Sample: Read gate G-1 of R-TRADE-0042. Get its GATE_OPENED event and its decision or None.
    rows = tx.all(
        "SELECT * FROM agc_events WHERE run_id = %s AND kind IN ('GATE_OPENED', 'GATE_DECIDED') "
        "ORDER BY seq",
        (run_id,),
    )
    opened = decided = None
    for event in map(event_of, rows):
        if event.body.get("gate_id") != gate_id:
            continue
        if event.kind == EventKind.GATE_OPENED.value:
            opened = event
        elif decided is None:
            decided = event
    return opened, decided


def last_wait(tx: Tx, run_id: str) -> Event | None:
    # Sample: Timer T-1 fired. Gate G-1 opened later. The last wait event is GATE_OPENED.
    row = tx.one(
        "SELECT * FROM agc_events WHERE run_id = %s AND kind IN ('GATE_OPENED', 'TIMER_SET') "
        "ORDER BY seq DESC LIMIT 1",
        (run_id,),
    )
    return None if row is None else event_of(row)


def enter_wait(tx: Tx, run: dict[str, Any], kind: EventKind, body: dict[str, Any]) -> Event:
    # Sample: Open gate G-1 with 1 open intent. Raise OPEN_INTENT. The state stays RUNNING.
    effects = load_effects(tx, run["run_id"])
    if any(e.state == EffectState.INTENT for e in effects.values()):
        raise AgencoveryError(ErrorCode.OPEN_INTENT, run["run_id"])
    if run["state"] != RunState.RUNNING.value:
        raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run["state"])
    event = build_event(tx, run, kind, body)
    set_state(run, RunState.WAITING)
    commit_event(tx, run, event)
    save_run(tx, run)
    return event


class GateOps(Base):
    def open_gate(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        gate_id: str,
        proposal_digest: str,
        expires_at: str | None = None,
    ) -> Event:
        # Sample: Open G-1 for digest D1 of "sell 100 shares of B-77". The state becomes WAITING.
        _name(gate_id, "gate_id")
        _digest(proposal_digest, "proposal_digest")
        if expires_at is not None:
            _time(expires_at, "expires_at")
        body = {"gate_id": gate_id, "proposal_digest": proposal_digest, "expires_at": expires_at}
        _stored(body)

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            if gate_events(tx, run_id, gate_id)[0] is not None:
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, gate_id)
            return enter_wait(tx, run, EventKind.GATE_OPENED, body)

        return self._run(work)

    def decide_gate(
        self,
        run_id: str,
        *,
        tenant: str,
        gate_id: str,
        proposal_digest: str,
        decision: str,
        actor: str,
    ) -> Event:
        # Sample: Send APPROVE for D2 to a gate with D1. Raise BAD_ARGUMENT. The run stays WAITING.
        # Sample: Send APPROVE for D1 two times. The second call returns the first event.
        _name(gate_id, "gate_id")
        _digest(proposal_digest, "proposal_digest")
        _name(decision, "decision")
        _name(actor, "actor")
        body = {
            "gate_id": gate_id,
            "proposal_digest": proposal_digest,
            "decision": decision,
            "actor": actor,
        }
        _stored(body)

        def work(tx: Tx) -> Event:
            run = get_run_row(tx, run_id, tenant)
            opened, decided = gate_events(tx, run_id, gate_id)
            if opened is None:
                raise AgencoveryError(ErrorCode.NOT_FOUND, gate_id)
            if opened.body["proposal_digest"] != proposal_digest:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "proposal_digest")
            if decided is not None:
                if decided.body["decision"] != decision:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, gate_id)
                return decided
            if run["state"] != RunState.WAITING.value:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run["state"])
            event = build_event(tx, run, EventKind.GATE_DECIDED, body)
            set_state(run, RunState.PENDING)
            commit_event(tx, run, event)
            save_run(tx, run)
            return event

        return self._run(work)

    def set_timer(
        self, run_id: str, generation: int, *, tenant: str, timer_id: str, fire_at: str
    ) -> Event:
        # Sample: Set T-1 for 09:00 in RUNNING. The state becomes WAITING. Set T-1 again: refused.
        _name(timer_id, "timer_id")
        _time(fire_at, "fire_at")
        body = {"timer_id": timer_id, "fire_at": fire_at}

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            rows = tx.all(
                "SELECT * FROM agc_events WHERE run_id = %s AND kind = 'TIMER_SET'", (run_id,)
            )
            if any(event_of(r).body.get("timer_id") == timer_id for r in rows):
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, timer_id)
            return enter_wait(tx, run, EventKind.TIMER_SET, body)

        return self._run(work)

    def _due(
        self, now: datetime | None, limit: int, kind: EventKind, field: str
    ) -> list[tuple[str, str]]:
        _count(limit, "limit", 1)
        name = "timer_id" if kind == EventKind.TIMER_SET else "gate_id"

        def work(tx: Tx) -> list[tuple[str, str]]:
            stamp = tx.now() if now is None else now.astimezone(UTC)
            found: list[tuple[str, str]] = []
            runs = tx.all(
                "SELECT * FROM agc_runs WHERE state = 'WAITING' ORDER BY created_at, run_id "
                "FOR UPDATE SKIP LOCKED"
            )
            for run in runs:
                if len(found) >= limit:
                    break
                last = last_wait(tx, run["run_id"])
                if last is None or last.kind != kind.value or last.body.get(field) is None:
                    continue
                if parse_rfc3339(last.body[field]) > stamp:
                    continue
                if kind == EventKind.TIMER_SET:
                    event = build_event(
                        tx, run, EventKind.TIMER_FIRED, {"timer_id": last.body["timer_id"]}
                    )
                    set_state(run, RunState.PENDING)
                    commit_event(tx, run, event)
                    save_run(tx, run)
                else:
                    finish_run(tx, run, RunState.EXPIRED, None)
                found.append((run["run_id"], str(last.body[name])))
            return found

        return self._run(work)

    def fire_due_timers(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[tuple[str, str]]:
        # Sample: T-1 is due at 09:00. Call at 09:01. Get (R-1, T-1). Call again: none.
        return self._due(now, limit, EventKind.TIMER_SET, "fire_at")

    def expire_due_gates(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[tuple[str, str]]:
        # Sample: Gate G-1 expires at 09:00. Call at 09:01 with no decision. The run is EXPIRED.
        return self._due(now, limit, EventKind.GATE_OPENED, "expires_at")
