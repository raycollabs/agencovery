from dataclasses import dataclass

from agencovery.engine.lease import LeaseKeeper
from agencovery.model import AgencoveryError, ErrorCode, Event, EventKind

DECISION_NOTE = "decision"


@dataclass(frozen=True)
class DecisionView:
    decision_id: str
    rule_id: str
    rule_version: int
    effect_keys: tuple[str, ...]
    stale: bool


def record_decision(
    lease: LeaseKeeper,
    decision_id: str,
    rule_id: str,
    rule_version: int,
    effect_keys: tuple[str, ...] = (),
) -> Event:
    # Sample: Decision D-1 uses rule DR-7 version 2 and booked lot-1. Get a NOTE event.
    return lease.call(
        lease.store.append_note,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        app_kind=DECISION_NOTE,
        body={
            "decision_id": decision_id,
            "rule_id": rule_id,
            "rule_version": rule_version,
            "effect_keys": list(effect_keys),
        },
    )


def read_decisions(events: list[Event]) -> list[DecisionView]:
    # Sample: D-1 used DR-7 v2. DERIVED_INVALIDATED for D-1 and v3 exists. D-1 reads as stale.
    marks = {
        (str(e.body["decision_id"]), int(e.body["rule_version"]))
        for e in events
        if e.kind == EventKind.DERIVED_INVALIDATED.value
    }
    found: dict[str, DecisionView] = {}
    for e in events:
        if e.kind == EventKind.NOTE.value and e.body.get("app_kind") == DECISION_NOTE:
            data = e.body["body"]
            name = str(data["decision_id"])
            found[name] = DecisionView(
                name,
                str(data["rule_id"]),
                int(data["rule_version"]),
                tuple(data["effect_keys"]),
                any(k == name and v > int(data["rule_version"]) for k, v in marks),
            )
    return list(found.values())


def invalidate_rule(lease: LeaseKeeper, rule_id: str, new_version: int) -> list[str]:
    # Sample: Publish DR-7 v3. D-1 (v2) is marked. A second call marks none. Booked D-2: review.
    events = lease.call(lease.store.read_events, lease.run_id, tenant=lease.tenant)
    done = {
        (str(e.body["decision_id"]), int(e.body["rule_version"]))
        for e in events
        if e.kind == EventKind.DERIVED_INVALIDATED.value
    }
    marked: list[str] = []
    for view in read_decisions(events):
        if view.rule_id != rule_id or view.rule_version >= new_version:
            continue
        if (view.decision_id, new_version) in done:
            continue
        lease.call(
            lease.store.append_engine_event,
            lease.run_id,
            lease.generation,
            tenant=lease.tenant,
            kind=EventKind.DERIVED_INVALIDATED.value,
            body={
                "decision_id": view.decision_id,
                "rule_id": rule_id,
                "rule_version": new_version,
                "had_effect": bool(view.effect_keys),
            },
        )
        marked.append(view.decision_id)
        if view.effect_keys:
            lease.call(
                lease.store.mark_review,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=view.effect_keys[0],
                code=ErrorCode.STALE_DECISION,
            )
    return marked


def require_fresh(view: DecisionView) -> None:
    # Sample: Read stale D-1 and call this. Raise STALE_DECISION. Fresh D-1 passes.
    if view.stale:
        raise AgencoveryError(ErrorCode.STALE_DECISION, view.decision_id)
