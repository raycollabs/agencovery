import json
from typing import Any

from agencovery.model import (
    ACTIVE_STATES,
    AgencoveryError,
    Decision,
    EffectClass,
    EffectRecord,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    Outcome,
    RecoveryPolicy,
    Reservation,
    RunState,
    RunView,
    check_transition,
    event_digest,
    first_prev_digest,
)
from agencovery.model.digest import EVENT_VERSION, rfc3339
from agencovery.store.memory import _generation, _name, _stored, _text
from agencovery.store.postgres.conn import Tx

RUN_COLUMNS = (
    "state, generation, owner, lease_until, resume_count, cancel_requested, "
    "last_checkpoint_seq, last_seq, end_code, wait_code, totals_dirty"
)


def body_of(row: dict[str, Any]) -> Any:
    # Sample: Read body_text "not json" of seq 3. Get BAD_DIGEST with the detail "seq 3".
    try:
        return json.loads(row["body_text"])
    except ValueError:
        raise AgencoveryError(ErrorCode.BAD_DIGEST, f"seq {row['seq']}") from None


def event_of(row: dict[str, Any]) -> Event:
    # Sample: Read a row of seq 3 with a body text. Get an Event with a dict body.
    return Event(
        row["v"],
        row["run_id"],
        row["seq"],
        row["generation"],
        row["kind"],
        row["at"],
        row["effect_key"],
        row["attempt"],
        body_of(row),
        row["payload_digest"],
        row["prev_digest"],
        row["digest"],
    )


def effect_of(row: dict[str, Any]) -> EffectRecord:
    return EffectRecord(
        row["run_id"],
        row["effect_key"],
        row["attempt"],
        EffectClass(row["safety_class"]),
        row["request_digest"],
        EffectState(row["state"]),
        row["reserved_micro_usd"],
        row["charged_micro_usd"],
        Reservation(row["reservation"]),
        None if row["outcome"] is None else Outcome(row["outcome"]),
        row["result_digest"],
        False,
        None if row["decision"] is None else Decision(row["decision"]),
    )


def view_of(run: dict[str, Any]) -> RunView:
    return RunView(
        run_id=run["run_id"],
        tenant=run["tenant"],
        request_key=run["request_key"],
        spec_digest=run["spec_digest"],
        state=RunState(run["state"]),
        generation=run["generation"],
        owner=run["owner"],
        lease_until=None if run["lease_until"] is None else rfc3339(run["lease_until"]),
        resume_count=run["resume_count"],
        max_resumes=run["max_resumes"],
        code_revision=run["code_revision"],
        pins=dict(run["pins"]),
        recovery_policy=RecoveryPolicy(run["recovery_policy"]),
        cancel_requested=run["cancel_requested"],
        last_seq=run["last_seq"],
        last_checkpoint_seq=run["last_checkpoint_seq"],
        max_micro_usd=run["max_micro_usd"],
        reserved_micro_usd=run["reserved_micro_usd"],
        charged_micro_usd=run["charged_micro_usd"],
        totals_dirty=False,
        end_code=None if run["end_code"] is None else ErrorCode(run["end_code"]),
        requester=run["requester"],
        principal=run["principal"],
        created_at=rfc3339(run["created_at"]),
        wait_code=None if run["wait_code"] is None else ErrorCode(run["wait_code"]),
    )


def get_run_row(tx: Tx, run_id: str, tenant: str, lock: bool = True) -> dict[str, Any]:
    # Sample: Get R-TRADE-0042 of T-ACME as T-OTHER. Raise RUN_NOT_FOUND with the ID only.
    _text(run_id, "run_id")
    _name(tenant, "tenant")
    sql = "SELECT * FROM agc_runs WHERE run_id = %s AND tenant = %s"
    row = tx.one(sql + " FOR UPDATE" if lock else sql, (run_id, tenant))
    if row is None:
        raise AgencoveryError(ErrorCode.RUN_NOT_FOUND, run_id)
    return row


def fence(tx: Tx, run_id: str, generation: int, tenant: str) -> dict[str, Any]:
    # Sample: Write as generation 1 after the run moved to generation 2. Raise STALE_GENERATION.
    _generation(generation)
    run = get_run_row(tx, run_id, tenant)
    live = RunState(run["state"]) in ACTIVE_STATES and run["lease_until"] is not None
    if not live or generation != run["generation"] or run["lease_until"] <= tx.now():
        raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
    return run


def save_run(tx: Tx, run: dict[str, Any]) -> None:
    tx.run(
        "UPDATE agc_runs SET state = %s, generation = %s, owner = %s, lease_until = %s, "
        "resume_count = %s, cancel_requested = %s, last_checkpoint_seq = %s, last_seq = %s, "
        "end_code = %s, wait_code = %s, totals_dirty = %s WHERE run_id = %s AND tenant = %s",
        (
            run["state"],
            run["generation"],
            run["owner"],
            run["lease_until"],
            run["resume_count"],
            run["cancel_requested"],
            run["last_checkpoint_seq"],
            run["last_seq"],
            run["end_code"],
            run["wait_code"],
            run["totals_dirty"],
            run["run_id"],
            run["tenant"],
        ),
    )


def set_state(run: dict[str, Any], new: RunState) -> None:
    check_transition(RunState(run["state"]), new)
    run["state"] = new.value
    if new not in ACTIVE_STATES:
        run["owner"] = None
        run["lease_until"] = None


def tail_of(tx: Tx, run_id: str) -> tuple[int, str] | None:
    if run_id not in tx.tails:
        row = tx.one(
            "SELECT seq, digest FROM agc_events WHERE run_id = %s ORDER BY seq DESC LIMIT 1",
            (run_id,),
        )
        tx.tails[run_id] = None if row is None else (row["seq"], row["digest"])
    return tx.tails[run_id]


def build_event(
    tx: Tx,
    run: dict[str, Any],
    kind: EventKind,
    body: dict[str, Any],
    *,
    effect_key: str | None = None,
    attempt: int | None = None,
    payload_digest: str | None = None,
    generation: int | None = None,
) -> Event:
    # Sample: Build a note of 64 levels before any write. A body of 65 levels raises.
    stored = _stored(body)
    run_id = run["run_id"]
    generation = run["generation"] if generation is None else generation
    tail = tail_of(tx, run_id)
    seq = 1 if tail is None else tail[0] + 1
    prev = first_prev_digest(run_id) if tail is None else tail[1]
    at = rfc3339(tx.now())
    digest = event_digest(
        run_id=run_id,
        seq=seq,
        generation=generation,
        kind=kind.value,
        at=at,
        effect_key=effect_key,
        attempt=attempt,
        body=stored,
        payload_digest=payload_digest,
        prev_digest=prev,
    )
    return Event(
        EVENT_VERSION,
        run_id,
        seq,
        generation,
        kind.value,
        at,
        effect_key,
        attempt,
        stored,
        payload_digest,
        prev,
        digest,
    )


def commit_event(tx: Tx, run: dict[str, Any], event: Event) -> Event:
    text = json.dumps(dict(event.body), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    tx.run(
        "INSERT INTO agc_events (run_id, seq, v, generation, kind, at, effect_key, attempt, "
        "body_text, payload_digest, prev_digest, digest) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            event.run_id,
            event.seq,
            event.v,
            event.generation,
            event.kind,
            event.at,
            event.effect_key,
            event.attempt,
            text,
            event.payload_digest,
            event.prev_digest,
            event.digest,
        ),
    )
    tx.tails[event.run_id] = (event.seq, event.digest)
    run["last_seq"] = event.seq
    return event


def append_event(
    tx: Tx, run: dict[str, Any], kind: EventKind, body: dict[str, Any], **extra: Any
) -> Event:
    return commit_event(tx, run, build_event(tx, run, kind, body, **extra))
