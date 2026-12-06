from typing import Any

from agencovery.model import (
    AgencoveryError,
    Decision,
    ErrorCode,
    Event,
    EventKind,
    RunState,
)
from agencovery.store.memory import _coerce, _count, _digest, _stored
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
from agencovery.store.postgres.effect_util import (
    apply_decision,
    check_decision_input,
    need_payload,
    repeat,
)
from agencovery.store.postgres.lifecycle import finish_run, load_effects


def review_repeat(
    run: dict[str, Any],
    events: list[Event],
    key: str,
    sent: dict[str, Any],
    stop_state: RunState,
    review_seq: int | None,
) -> Event | None:
    # Sample: Resolve a closed review again as STOP with FAILED. Same input returns the event.
    # Sample: Resolve review_seq 9 that no NEEDS_REVIEW event has. Raise NOT_FOUND.
    marks = [i for i, e in enumerate(events) if e.kind == EventKind.NEEDS_REVIEW.value]
    if review_seq is None:
        if run["state"] == RunState.NEEDS_REVIEW.value or not marks:
            return None
        start = marks[-1]
        if events[start].effect_key != key:
            return None
    else:
        start = review_seq - 1
        if start not in marks or events[start].effect_key != key:
            raise AgencoveryError(ErrorCode.NOT_FOUND, "review_seq")
    later = [m for m in marks if m > start]
    stop = later[0] if later else len(events)
    for i in range(start + 1, stop):
        if events[i].kind != EventKind.REVIEW_RESOLVED.value:
            continue
        stored = repeat(events[i], sent)
        if sent["decision"] == Decision.STOP.value:
            nxt = events[i + 1] if i + 1 < len(events) else None
            if nxt is None or nxt.body.get("state") != stop_state.value:
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "stop_state")
        return stored
    if review_seq is not None and start != marks[-1]:
        raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "review_seq")
    return None


class ReviewOps(Base):
    def mark_review(
        self, run_id: str, generation: int, *, tenant: str, effect_key: str, code: ErrorCode
    ) -> Event:
        # Sample: Mark review with MODEL_CALL_UNKNOWN. The state becomes NEEDS_REVIEW.
        _digest(effect_key, "effect_key")
        code = _coerce(ErrorCode, code, "code")

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            effects = load_effects(tx, run_id)
            if not any(k == effect_key for (k, _) in effects):
                raise AgencoveryError(ErrorCode.NOT_FOUND, effect_key)
            event = build_event(
                tx, run, EventKind.NEEDS_REVIEW, {"code": code.value}, effect_key=effect_key
            )
            set_state(run, RunState.NEEDS_REVIEW)
            run["wait_code"] = code.value
            commit_event(tx, run, event)
            save_run(tx, run)
            return event

        return self._run(work)

    def resolve_review(
        self,
        run_id: str,
        *,
        tenant: str,
        effect_key: str,
        decision: Decision,
        actor: str,
        evidence_digest: str | None,
        result_digest: str | None = None,
        result_payload_digest: str | None = None,
        stop_state: RunState = RunState.FAILED,
        review_seq: int | None = None,
    ) -> Event:
        # Sample: Resolve as the requester U-ANA. Get PERMISSION_DENIED. Resolve as O-7. Pass.
        if review_seq is not None:
            _count(review_seq, "review_seq", 1)
        _digest(effect_key, "effect_key")
        decision = _coerce(Decision, decision, "decision")
        stop_state = _coerce(RunState, stop_state, "stop_state")
        if stop_state not in (RunState.FAILED, RunState.CANCELLED):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "stop_state")
        check_decision_input(
            decision, actor, (evidence_digest, result_digest, result_payload_digest), result_digest
        )
        if decision == Decision.HELD_UNKNOWN:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
        sent = {
            "decision": decision.value,
            "actor": actor,
            "evidence_digest": evidence_digest,
            "result_digest": result_digest,
            "result_payload_digest": result_payload_digest,
        }
        _stored(sent)

        def work(tx: Tx) -> Event:
            run = get_run_row(tx, run_id, tenant)
            rows = tx.all("SELECT * FROM agc_events WHERE run_id = %s ORDER BY seq", (run_id,))
            events = [event_of(r) for r in rows]
            again = review_repeat(run, events, effect_key, sent, stop_state, review_seq)
            if again is not None:
                return again
            if run["state"] != RunState.NEEDS_REVIEW.value:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run["state"])
            marks = [e for e in events if e.kind == EventKind.NEEDS_REVIEW.value]
            if not marks or marks[-1].effect_key != effect_key:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "key not under review")
            if actor in (run["requester"], run["principal"]):
                raise AgencoveryError(ErrorCode.PERMISSION_DENIED, "actor")
            need_payload(tx, tenant, result_payload_digest)
            event = build_event(
                tx,
                run,
                EventKind.REVIEW_RESOLVED,
                sent,
                effect_key=effect_key,
                payload_digest=result_payload_digest,
            )
            if decision not in (Decision.STOP, Decision.CONTINUE):
                effects = load_effects(tx, run_id)
                latest = max((a for (k, a) in effects if k == effect_key), default=0)
                apply_decision(tx, run, effects, effect_key, latest, decision, result_digest)
            commit_event(tx, run, event)
            if decision == Decision.STOP:
                finish_run(tx, run, stop_state, ErrorCode.OPERATOR_STOP)
            else:
                set_state(run, RunState.PENDING)
                run["wait_code"] = None
                save_run(tx, run)
            return event

        return self._run(work)
