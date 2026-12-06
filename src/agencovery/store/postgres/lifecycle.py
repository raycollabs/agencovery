from dataclasses import replace
from typing import Any

from agencovery.model import (
    AgencoveryError,
    EffectRecord,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    RecoveryPolicy,
    Reservation,
    RunState,
    RunView,
    check_transition,
)
from agencovery.model.digest import rfc3339
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import (
    append_event,
    build_event,
    commit_event,
    effect_of,
    save_run,
    set_state,
    view_of,
)


def load_effects(tx: Tx, run_id: str) -> dict[tuple[str, int], EffectRecord]:
    rows = tx.all(
        'SELECT * FROM agc_effects WHERE run_id = %s ORDER BY effect_key COLLATE "C", attempt',
        (run_id,),
    )
    return {(r["effect_key"], r["attempt"]): effect_of(r) for r in rows}


def save_effect(tx: Tx, effect: EffectRecord) -> None:
    tx.run(
        "INSERT INTO agc_effects (run_id, effect_key, attempt, safety_class, request_digest, "
        "state, reserved_micro_usd, charged_micro_usd, reservation, outcome, result_digest, "
        "decision) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (run_id, effect_key, attempt) DO UPDATE SET state = EXCLUDED.state, "
        "charged_micro_usd = EXCLUDED.charged_micro_usd, reservation = EXCLUDED.reservation, "
        "outcome = EXCLUDED.outcome, result_digest = EXCLUDED.result_digest, "
        "decision = EXCLUDED.decision",
        (
            effect.run_id,
            effect.effect_key,
            effect.attempt,
            effect.safety_class.value,
            effect.request_digest,
            effect.state.value,
            effect.reserved_micro_usd,
            effect.charged_micro_usd,
            effect.reservation.value,
            None if effect.outcome is None else effect.outcome.value,
            effect.result_digest,
            None if effect.decision is None else effect.decision.value,
        ),
    )


def current_view(tx: Tx, run: dict[str, Any]) -> RunView:
    # Sample: Read a run with a dirty flag and 1 held reserve of 40000. Get reserved 40000.
    if run["totals_dirty"]:
        fresh = tx.one(
            "UPDATE agc_runs SET totals_dirty = false, "
            "reserved_micro_usd = COALESCE((SELECT sum(reserved_micro_usd) FROM agc_effects "
            "WHERE run_id = %s AND reservation IN ('HELD', 'HELD_UNKNOWN')), 0), "
            "charged_micro_usd = COALESCE((SELECT sum(charged_micro_usd) FROM agc_effects "
            "WHERE run_id = %s), 0) WHERE run_id = %s RETURNING reserved_micro_usd, "
            "charged_micro_usd",
            (run["run_id"], run["run_id"], run["run_id"]),
        )
        if fresh is not None:
            run["reserved_micro_usd"] = fresh["reserved_micro_usd"]
            run["charged_micro_usd"] = fresh["charged_micro_usd"]
        run["totals_dirty"] = False
    return view_of(run)


def finish_run(tx: Tx, run: dict[str, Any], state: RunState, code: ErrorCode | None) -> Event:
    # Sample: End a FAILED run with 1 open intent. The reserve is HELD_UNKNOWN. Body: 1.
    check_transition(RunState(run["state"]), state)
    effects = load_effects(tx, run["run_id"])
    open_keys = [k for k, e in effects.items() if e.state == EffectState.INTENT]
    if open_keys and state == RunState.SUCCEEDED:
        raise AgencoveryError(ErrorCode.OPEN_INTENT, run["run_id"])
    body = {
        "state": state.value,
        "code": code.value if code else None,
        "open_intents": len(open_keys),
    }
    event = build_event(tx, run, EventKind.ENDED, body)
    for key in open_keys:
        save_effect(tx, replace(effects[key], reservation=Reservation.HELD_UNKNOWN))
    run["totals_dirty"] = run["totals_dirty"] or bool(open_keys)
    set_state(run, state)
    run["end_code"] = code.value if code else None
    run["wait_code"] = None
    commit_event(tx, run, event)
    save_run(tx, run)
    return event


def end_expired(tx: Tx, run: dict[str, Any]) -> bool:
    # Sample: Expire R-TRADE-0042 at resume limit 0. It ends FAILED with RESUME_LIMIT. Get True.
    old = {
        "generation": run["generation"],
        "worker": run["owner"],
        "lease_until": None if run["lease_until"] is None else rfc3339(run["lease_until"]),
    }
    append_event(tx, run, EventKind.LEASE_EXPIRED, old)
    if run["cancel_requested"]:
        finish_run(tx, run, RunState.CANCELLED, None)
    elif run["recovery_policy"] == RecoveryPolicy.OFF.value:
        finish_run(tx, run, RunState.LOST, ErrorCode.RECOVERY_OFF)
    elif run["resume_count"] >= run["max_resumes"]:
        finish_run(tx, run, RunState.FAILED, ErrorCode.RESUME_LIMIT)
    else:
        return False
    return True
