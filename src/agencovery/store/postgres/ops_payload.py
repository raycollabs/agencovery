import json
from typing import Any

from agencovery.model import (
    END_STATES,
    AgencoveryError,
    ErrorCode,
    EventKind,
    RunState,
    sha256_hex,
)
from agencovery.store.memory import _digest, _name
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import append_event, get_run_row, save_run

LIVE_REFS_SQL = (
    "SELECT e.payload_digest AS d FROM agc_events e JOIN agc_runs r ON r.run_id = e.run_id "
    "WHERE r.tenant = %s AND r.state NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST') "
    "AND e.payload_digest IS NOT NULL "
    "UNION "
    "SELECT kv.value #>> '{}' AS d FROM agc_events e JOIN agc_runs r ON r.run_id = e.run_id, "
    "LATERAL jsonb_each(e.body_text::jsonb) kv "
    "WHERE r.tenant = %s AND r.state NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST') "
    "AND right(kv.key, 14) = 'payload_digest' AND jsonb_typeof(kv.value) = 'string'"
)


def run_refs(tx: Tx, run_id: str) -> set[str]:
    # Sample: Run A has result_payload_digest D1 in a body and payload_digest D2. Get {D1, D2}.
    found: set[str] = set()
    for row in tx.all(
        "SELECT payload_digest, body_text FROM agc_events WHERE run_id = %s ORDER BY seq",
        (run_id,),
    ):
        if row["payload_digest"]:
            found.add(row["payload_digest"])
        for key, value in json.loads(row["body_text"]).items():
            if key.endswith("payload_digest") and isinstance(value, str):
                found.add(value)
    return found


class PayloadOps(Base):
    def put_payload(self, *, tenant: str, data: bytes) -> str:
        # Sample: Put b"order 100 shares" for T-ACME twice. Get the same digest both times.
        _name(tenant, "tenant")
        if not isinstance(data, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "data")
        digest = sha256_hex(data)

        def work(tx: Tx) -> str:
            tx.run(
                "INSERT INTO agc_payloads (tenant, digest, data) VALUES (%s, %s, %s) "
                "ON CONFLICT (tenant, digest) DO UPDATE SET data = EXCLUDED.data, "
                "purged_at = NULL WHERE agc_payloads.data IS NULL",
                (tenant, digest, data),
            )
            return digest

        return self._run(work)

    def get_payload(self, digest: str, *, tenant: str) -> bytes:
        # Sample: Get "abc". Raise BAD_DIGEST with detail "digest". The value is not in the detail.
        _digest(digest, "digest")
        _name(tenant, "tenant")

        def work(tx: Tx) -> bytes:
            row = tx.one(
                "SELECT data FROM agc_payloads WHERE tenant = %s AND digest = %s",
                (tenant, digest),
            )
            if row is None:
                raise AgencoveryError(ErrorCode.NOT_FOUND, digest)
            if row["data"] is None:
                raise AgencoveryError(ErrorCode.PAYLOAD_PURGED, digest)
            return bytes(row["data"])

        return self._run(work)

    def purge_payloads(self, run_id: str, *, tenant: str, actor: str, reason: str) -> int:
        # Sample: Purge an ended run with 3 payloads. Get 3. Read one. Raise PAYLOAD_PURGED.
        # Sample: Purge the same run again with reason "". Raise BAD_ARGUMENT. With a reason, get 0.
        _name(actor, "actor")
        _name(reason, "reason")

        def work(tx: Tx) -> int:
            run = get_run_row(tx, run_id, tenant)
            if RunState(run["state"]) not in END_STATES:
                raise AgencoveryError(ErrorCode.RUN_NOT_ENDED, run_id)
            wanted = sorted(run_refs(tx, run_id))
            held: list[str] = []
            if wanted:
                rows = tx.all(
                    "SELECT digest FROM agc_payloads WHERE tenant = %s AND digest = ANY(%s) "
                    "AND data IS NOT NULL ORDER BY digest FOR UPDATE",
                    (run["tenant"], wanted),
                )
                held = [r["digest"] for r in rows]
            live = {r["d"] for r in tx.all(LIVE_REFS_SQL, (run["tenant"], run["tenant"]))}
            purged = [d for d in held if d not in live]
            kept = len(held) - len(purged)
            body: dict[str, Any] = {
                "count": len(purged),
                "kept_shared": kept,
                "actor": actor,
                "reason": reason,
            }
            append_event(tx, run, EventKind.PAYLOAD_PURGED, body)
            if purged:
                tx.run(
                    "UPDATE agc_payloads SET data = NULL, purged_at = %s "
                    "WHERE tenant = %s AND digest = ANY(%s)",
                    (tx.now(), run["tenant"], purged),
                )
                for digest in purged:
                    tx.run(
                        "INSERT INTO agc_purge_audit (tenant, run_id, digest, actor, reason, at) "
                        "VALUES (%s, %s, %s, %s, %s, %s)",
                        (run["tenant"], run_id, digest, actor, reason, tx.now()),
                    )
            save_run(tx, run)
            return len(purged)

        return self._run(work)
