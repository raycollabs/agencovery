import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from agencovery.model import (
    CheckpointRecord,
    Decision,
    EffectClass,
    EffectRecord,
    EffectState,
    ErrorCode,
    Event,
    Outcome,
    RecoveryPolicy,
    Reservation,
    RunState,
)
from agencovery.store.memory import _Run

HEADER = [
    "tenant",
    "request_key",
    "spec_digest",
    "state",
    "code_revision",
    "pins",
    "recovery_policy",
    "max_resumes",
    "max_micro_usd",
    "requester",
    "principal",
    "created_at",
    "generation",
    "owner",
    "lease_until",
    "resume_count",
    "cancel_requested",
    "last_checkpoint_seq",
    "last_seq",
    "end_code",
    "wait_code",
    "totals_dirty",
    "reserved_micro_usd",
    "charged_micro_usd",
]
SELECT_RUN = f"SELECT {', '.join(HEADER)}, row_version FROM runs WHERE run_id = ?"  # noqa: S608


def _value(item: Any) -> Any:
    return item.value if hasattr(item, "value") else item


def header_of(run: _Run) -> tuple[Any, ...]:
    # Sample: Read the header of R-TRADE-0042 in PENDING. Get state "PENDING" and 0 resumes.
    values = [getattr(run, name) for name in HEADER]
    values[HEADER.index("pins")] = json.dumps(run.pins, sort_keys=True, ensure_ascii=False)
    for flag in ("cancel_requested", "totals_dirty"):
        values[HEADER.index(flag)] = int(getattr(run, flag))
    return tuple(_value(v) for v in values)


@dataclass
class Snapshot:
    # Sample: Keep 6 events and 2 effects at load time. Write only later changes at the end.
    header: tuple[Any, ...]
    version: int
    n_events: int
    effects: dict[tuple[str, int], EffectRecord]
    n_checkpoints: int
    pending: list[Any] = field(default_factory=list)


def _optional(kind: Any, value: Any) -> Any:
    return None if value is None else kind(value)


def load_run(conn: sqlite3.Connection, run_id: str) -> tuple[_Run, Snapshot] | None:
    # Sample: Load R-TRADE-0042 with 6 events. Get the run and a snapshot of 6 events.
    row = conn.execute(SELECT_RUN, (run_id,)).fetchone()
    if row is None:
        return None
    named = dict(zip(HEADER, row[:-1], strict=True))
    run = _Run(
        run_id=run_id,
        tenant=named["tenant"],
        request_key=named["request_key"],
        spec_digest=named["spec_digest"],
        state=RunState(named["state"]),
        code_revision=named["code_revision"],
        pins=json.loads(named["pins"]),
        recovery_policy=RecoveryPolicy(named["recovery_policy"]),
        max_resumes=named["max_resumes"],
        max_micro_usd=named["max_micro_usd"],
        requester=named["requester"],
        principal=named["principal"],
        created_at=named["created_at"],
        generation=named["generation"],
        owner=named["owner"],
        lease_until=named["lease_until"],
        resume_count=named["resume_count"],
        cancel_requested=bool(named["cancel_requested"]),
        last_checkpoint_seq=named["last_checkpoint_seq"],
        last_seq=named["last_seq"],
        end_code=_optional(ErrorCode, named["end_code"]),
        wait_code=_optional(ErrorCode, named["wait_code"]),
        totals_dirty=bool(named["totals_dirty"]),
        reserved_micro_usd=named["reserved_micro_usd"],
        charged_micro_usd=named["charged_micro_usd"],
    )
    for e in conn.execute(
        "SELECT v, seq, generation, kind, at, effect_key, attempt, body, payload_digest, "
        "prev_digest, digest FROM events WHERE run_id = ? ORDER BY seq",
        (run_id,),
    ):
        body = json.loads(e[7])
        run.events.append(Event(e[0], run_id, e[1], e[2], e[3], e[4], e[5], e[6], body, *e[8:]))
    for f in conn.execute(
        "SELECT effect_key, attempt, safety_class, request_digest, state, reserved_micro_usd, "
        "charged_micro_usd, reservation, outcome, result_digest, superseded, decision "
        "FROM effects WHERE run_id = ?",
        (run_id,),
    ):
        run.effects[(f[0], f[1])] = EffectRecord(
            run_id,
            f[0],
            f[1],
            EffectClass(f[2]),
            f[3],
            EffectState(f[4]),
            f[5],
            f[6],
            Reservation(f[7]),
            _optional(Outcome, f[8]),
            f[9],
            bool(f[10]),
            _optional(Decision, f[11]),
        )
    for c in conn.execute(
        "SELECT seq, state_digest, state_payload_digest, blob_digest, workspace_digest, "
        "pins_digest, segment_root, checkpoint_digest FROM checkpoints "
        "WHERE run_id = ? ORDER BY seq",
        (run_id,),
    ):
        run.checkpoints.append(CheckpointRecord(run_id, *c))
    snap = Snapshot(
        header_of(run), row[-1], len(run.events), dict(run.effects), len(run.checkpoints)
    )
    return run, snap
