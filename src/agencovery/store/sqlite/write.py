import sqlite3
from dataclasses import astuple

from agencovery.model import AgencoveryError, ErrorCode
from agencovery.model.digest import EVENT_EXTRA_LEVELS, _canonical_json_levels
from agencovery.store.memory import _Run
from agencovery.store.sqlite.rows import HEADER, Snapshot, header_of

_MARKS = ", ".join("?" for _ in HEADER)
_INSERT_RUN = f"INSERT INTO runs (run_id, {', '.join(HEADER)}, row_version) VALUES (?, {_MARKS}, 0)"  # noqa: S608
_UPDATE_RUN = (
    f"UPDATE runs SET {', '.join(f'{n} = ?' for n in HEADER)}, row_version = row_version + 1 "  # noqa: S608
    "WHERE run_id = ? AND row_version = ?"
)
_REPLACE_EFFECT = (
    "INSERT OR REPLACE INTO effects (run_id, effect_key, attempt, safety_class, request_digest, "
    "state, reserved_micro_usd, charged_micro_usd, reservation, outcome, result_digest, "
    "superseded, decision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _insert_events(conn: sqlite3.Connection, run: _Run, start: int) -> None:
    # Sample: Write events 7 and 8 of R-TRADE-0042. Keep events 1 to 6 as they are.
    for e in run.events[start:]:
        conn.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run.run_id,
                e.seq,
                e.v,
                e.generation,
                e.kind,
                e.at,
                e.effect_key,
                e.attempt,
                _canonical_json_levels(dict(e.body), EVENT_EXTRA_LEVELS).decode("utf-8"),
                e.payload_digest,
                e.prev_digest,
                e.digest,
            ),
        )


def flush_run(conn: sqlite3.Connection, run: _Run, snap: Snapshot | None) -> None:
    # Sample: Change the state of R-TRADE-0042 and add event 7. Write 1 run row and 1 event row.
    header = header_of(run)
    if snap is None:
        conn.execute(_INSERT_RUN, (run.run_id, *header))
        done = Snapshot(header, 0, 0, {}, 0)
    else:
        done = snap
        if header != snap.header:
            changed = conn.execute(_UPDATE_RUN, (*header, run.run_id, snap.version))
            if changed.rowcount != 1:
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "run row changed")
    _insert_events(conn, run, done.n_events)
    for key, effect in run.effects.items():
        if done.effects.get(key) != effect:
            values = [v.value if hasattr(v, "value") else v for v in astuple(effect)]
            conn.execute(_REPLACE_EFFECT, values)
    for c in run.checkpoints[done.n_checkpoints :]:
        conn.execute(
            "INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                c.run_id,
                c.seq,
                c.state_digest,
                c.state_payload_digest,
                c.blob_digest,
                c.workspace_digest,
                c.pins_digest,
                c.segment_root,
                c.checkpoint_digest,
            ),
        )
