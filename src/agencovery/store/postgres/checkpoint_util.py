from typing import Any

from agencovery.model import CheckpointRecord, EventKind, digest_of, segment_root
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import build_event, commit_event, save_run, tail_of
from agencovery.store.postgres.effect_util import need_payload


def write_checkpoint(
    tx: Tx,
    run: dict[str, Any],
    tenant: str,
    *,
    state_digest: str,
    state_payload_digest: str,
    blob_digest: str | None,
    workspace_digest: str | None,
    pins_digest: str,
) -> CheckpointRecord:
    # Sample: Write a checkpoint after event 5. The record has seq 6 and a segment root.
    run_id = run["run_id"]
    need_payload(tx, tenant, state_payload_digest)
    tail = tail_of(tx, run_id)
    seq = 1 if tail is None else tail[0] + 1
    digests = tx.all(
        "SELECT digest FROM agc_events WHERE run_id = %s AND seq > %s AND seq < %s ORDER BY seq",
        (run_id, run["last_checkpoint_seq"], seq),
    )
    fields: dict[str, Any] = {
        "run_id": run_id,
        "seq": seq,
        "state_digest": state_digest,
        "state_payload_digest": state_payload_digest,
        "blob_digest": blob_digest,
        "workspace_digest": workspace_digest,
        "pins_digest": pins_digest,
        "segment_root": segment_root([d["digest"] for d in digests]),
    }
    record = CheckpointRecord(**fields, checkpoint_digest=digest_of(fields))
    event = build_event(
        tx,
        run,
        EventKind.CHECKPOINT,
        {**fields, "checkpoint_digest": record.checkpoint_digest},
        payload_digest=state_payload_digest,
    )
    commit_event(tx, run, event)
    tx.run(
        "INSERT INTO agc_checkpoints (run_id, seq, state_digest, state_payload_digest, "
        "blob_digest, workspace_digest, pins_digest, segment_root, checkpoint_digest) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        tuple(vars(record).values()),
    )
    run["last_checkpoint_seq"] = seq
    save_run(tx, run)
    return record
