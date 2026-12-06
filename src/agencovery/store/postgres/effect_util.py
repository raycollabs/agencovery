from dataclasses import replace
from typing import Any

from agencovery.model import (
    AgencoveryError,
    Decision,
    EffectClass,
    EffectRecord,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    Outcome,
    Reservation,
)
from agencovery.store.memory import _digest, _name
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import event_of
from agencovery.store.postgres.lifecycle import save_effect

Effects = dict[tuple[str, int], EffectRecord]


def need_payload(tx: Tx, tenant: str, digest: str | None) -> None:
    # Sample: Name a digest never put. Raise NOT_FOUND. Name a purged one. Raise PAYLOAD_PURGED.
    if digest is None:
        return
    row = tx.one(
        "SELECT data IS NULL AS purged FROM agc_payloads WHERE tenant = %s AND digest = %s "
        "FOR SHARE",
        (tenant, digest),
    )
    if row is None:
        raise AgencoveryError(ErrorCode.NOT_FOUND, digest)
    if row["purged"]:
        raise AgencoveryError(ErrorCode.PAYLOAD_PURGED, digest)


def find_event(tx: Tx, run_id: str, kind: EventKind, key: str, attempt: int) -> Event:
    row = tx.one(
        "SELECT * FROM agc_events WHERE run_id = %s AND kind = %s AND effect_key = %s "
        "AND attempt = %s ORDER BY seq LIMIT 1",
        (run_id, kind.value, key, attempt),
    )
    if row is None:
        raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "event missing")
    return event_of(row)


def last_event(tx: Tx, run_id: str, kind: EventKind) -> Event | None:
    # Sample: Ask for the last NEEDS_REVIEW event of a run with none. Get None.
    row = tx.one(
        "SELECT * FROM agc_events WHERE run_id = %s AND kind = %s ORDER BY seq DESC LIMIT 1",
        (run_id, kind.value),
    )
    return None if row is None else event_of(row)


def repeat(stored: Event, sent: dict[str, Any]) -> Event:
    # Sample: Repeat a receipt with charge 90 instead of 100. Get ALREADY_RECORDED. No event.
    for name, value in sent.items():
        if name == "usage":
            same = (stored.body.get(name) or {}) == (value or {})
        else:
            same = stored.body.get(name) == value
        if not same:
            raise AgencoveryError(ErrorCode.ALREADY_RECORDED, name)
    return stored


def committed_total(effects: Effects) -> int:
    held = (Reservation.HELD, Reservation.HELD_UNKNOWN)
    return sum(
        e.reserved_micro_usd if e.reservation in held else e.charged_micro_usd
        for e in effects.values()
    )


def accepted(effect: EffectRecord) -> bool:
    ok = effect.state == EffectState.RECEIPTED and effect.outcome == Outcome.OK
    happened = effect.state == EffectState.RESOLVED and effect.decision == Decision.HAPPENED
    return ok or happened


def check_new_attempt(effects: Effects, key: str, attempt: int, safety_class: EffectClass) -> None:
    # Sample: Attempt 1 of lot-1 has an OK receipt. Write attempt 2. Get ALREADY_RECORDED.
    earlier = {a: e for (k, a), e in effects.items() if k == key}
    if any(accepted(e) for e in earlier.values()):
        raise AgencoveryError(ErrorCode.ALREADY_RECORDED, key)
    if any(e.state == EffectState.INTENT for e in earlier.values()):
        raise AgencoveryError(ErrorCode.OPEN_INTENT, key)
    if attempt != max(earlier, default=0) + 1:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "attempt number")
    if earlier and earlier[1].safety_class != safety_class:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "safety class")


def check_decision_input(
    decision: Decision,
    actor: str,
    digests: tuple[str | None, ...],
    result_digest: str | None,
) -> None:
    # Sample: Resolve HAPPENED with no result digest. Get BAD_ARGUMENT. Add it. Pass.
    _name(actor, "actor")
    for text in digests:
        if text is not None:
            _digest(text, "digest")
    if (decision == Decision.HAPPENED) != (result_digest is not None):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "result digest")


def apply_decision(
    tx: Tx,
    run: dict[str, Any],
    effects: Effects,
    key: str,
    attempt: int,
    decision: Decision,
    result_digest: str | None,
) -> None:
    effect = effects.get((key, attempt))
    if effect is None or effect.state != EffectState.INTENT:
        raise AgencoveryError(ErrorCode.RECEIPT_WITHOUT_INTENT, key)
    model_call = effect.safety_class == EffectClass.MODEL_CALL
    if decision in (Decision.CHARGED, Decision.NOT_CHARGED) and not model_call:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
    if decision in (Decision.HAPPENED, Decision.NOT_HAPPENED) and model_call:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
    table = {
        Decision.CHARGED: (Reservation.COMMITTED, effect.reserved_micro_usd),
        Decision.NOT_CHARGED: (Reservation.RELEASED, 0),
        Decision.HAPPENED: (Reservation.COMMITTED, 0),
        Decision.NOT_HAPPENED: (Reservation.RELEASED, 0),
        Decision.HELD_UNKNOWN: (Reservation.HELD_UNKNOWN, 0),
    }
    if decision not in table:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
    reservation, charged = table[decision]
    save_effect(
        tx,
        replace(
            effect,
            state=EffectState.RESOLVED,
            reservation=reservation,
            charged_micro_usd=charged,
            result_digest=result_digest,
            decision=decision,
        ),
    )
    run["totals_dirty"] = True
