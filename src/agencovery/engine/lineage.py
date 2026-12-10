from dataclasses import dataclass
from datetime import datetime

from agencovery.engine.invalidate import DECISION_NOTE
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import AgencoveryError, ErrorCode, Event, EventKind
from agencovery.model.digest import parse_rfc3339, rfc3339

FACT_NOTE = "fact"


@dataclass(frozen=True)
class Fact:
    key: str
    value: str
    event_time: datetime
    record_time: datetime
    seq: int


def record_fact(lease: LeaseKeeper, key: str, value: str, event_time: datetime) -> Event:
    # Sample: At 12:00 record rule DR-7 is "v3" with event time 09:00. The event holds both times.
    return lease.call(
        lease.store.append_note,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        app_kind=FACT_NOTE,
        body={"key": key, "value": value, "event_time": rfc3339(event_time)},
    )


def facts_of(events: list[Event]) -> list[Fact]:
    # Sample: Two fact notes for DR-7 give two facts with event time and record time each.
    return [
        Fact(
            str(e.body["body"]["key"]),
            str(e.body["body"]["value"]),
            parse_rfc3339(str(e.body["body"]["event_time"])),
            parse_rfc3339(e.at),
            e.seq,
        )
        for e in events
        if e.kind == EventKind.NOTE.value and e.body.get("app_kind") == FACT_NOTE
    ]


def known_as_of(
    events: list[Event],
    key: str,
    *,
    event_time: datetime,
    record_time: datetime | None = None,
) -> Fact | None:
    # Sample: DR-7 v2 valid from 09:00 (recorded 09:00), v3 valid from 11:00. Ask 10:30. Get v2.
    # Sample: A late fact v3 for 09:00 was recorded at 12:00. Ask event 09:30, record 11:00. Get v2.
    found = [
        f
        for f in facts_of(events)
        if f.key == key
        and f.event_time <= event_time
        and (record_time is None or f.record_time <= record_time)
    ]
    if not found:
        return None
    return max(found, key=lambda f: (f.event_time, f.seq))


def decision_rule_version_at(events: list[Event], decision_id: str, record_time: datetime) -> int:
    # Sample: D-1 noted on v2 at 10:00 and on v3 at 11:00. Ask 10:30. Get 2. Ask 09:00: raise.
    best: tuple[int, int] | None = None
    for e in events:
        if e.kind != EventKind.NOTE.value or e.body.get("app_kind") != DECISION_NOTE:
            continue
        data = e.body["body"]
        if data["decision_id"] == decision_id and parse_rfc3339(e.at) <= record_time:
            best = (e.seq, int(data["rule_version"]))
    if best is None:
        raise AgencoveryError(ErrorCode.NOT_FOUND, decision_id)
    return best[1]
