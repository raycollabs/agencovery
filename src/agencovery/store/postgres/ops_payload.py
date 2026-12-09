import json
from datetime import timedelta
from typing import Any

from agencovery.model import (
    END_STATES,
    AgencoveryError,
    ErrorCode,
    EventKind,
    RunState,
    payload_address,
)
from agencovery.store.memory import _digest, _name
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import append_event, get_run_row, save_run

LIVE_REFS_SQL = (
    "SELECT e.payload_digest AS d FROM agc_events e JOIN agc_runs r ON r.run_id = e.run_id "
    "WHERE r.tenant = %s AND r.state NOT IN "
    "('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST', 'EXPIRED') "
    "AND e.payload_digest IS NOT NULL "
    "UNION "
    "SELECT kv.value #>> '{}' AS d FROM agc_events e JOIN agc_runs r ON r.run_id = e.run_id, "
    "LATERAL jsonb_each(e.body_text::jsonb) kv "
    "WHERE r.tenant = %s AND r.state NOT IN "
    "('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST', 'EXPIRED') "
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
    _payload_keys: dict[str, bytes]
    _payload_retention: int | None

    def _expire_payloads(self) -> None:
        # Sample: DR-7 expired 1 h ago and no live run names it. Purge it. Write 1 audit row.
        # Sample: DR-8 expired but a RUNNING run names it. Keep it. Write no audit row.
        def work(tx: Tx) -> None:
            now = tx.now()
            rows = tx.all(
                "SELECT tenant, digest, data FROM agc_payloads WHERE expires_at <= %s "
                "ORDER BY tenant, digest FOR UPDATE",
                (now,),
            )
            live: dict[str, set[str]] = {}
            for row in rows:
                tenant = row["tenant"]
                if tenant not in live:
                    refs = tx.all(LIVE_REFS_SQL, (tenant, tenant))
                    live[tenant] = {r["d"] for r in refs}
                if row["digest"] in live[tenant]:
                    continue
                if row["data"] is not None:
                    tx.run(
                        "UPDATE agc_payloads SET data = NULL, purged_at = %s, expires_at = NULL "
                        "WHERE tenant = %s AND digest = %s",
                        (now, tenant, row["digest"]),
                    )
                    tx.run(
                        "INSERT INTO agc_purge_audit (tenant, run_id, digest, actor, reason, at) "
                        "VALUES (%s, NULL, %s, 'sweep', 'retention', %s)",
                        (tenant, row["digest"], now),
                    )
                else:
                    tx.run(
                        "UPDATE agc_payloads SET expires_at = NULL WHERE tenant = %s "
                        "AND digest = %s",
                        (tenant, row["digest"]),
                    )

        self._run(work)

    def put_payload(self, *, tenant: str, data: bytes) -> str:
        # Sample: Put b"order 100 shares" for T-ACME twice. Get the same digest both times.
        _name(tenant, "tenant")
        if not isinstance(data, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "data")
        key = self._payload_keys.get(tenant)
        digest = payload_address(data, key)

        def work(tx: Tx) -> str:
            expires = None
            if self._payload_retention is not None:
                expires = tx.now() + timedelta(seconds=self._payload_retention)
            tx.run(
                "INSERT INTO agc_payloads (tenant, digest, data, keyed, expires_at) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant, digest) DO UPDATE SET "
                "data = COALESCE(agc_payloads.data, EXCLUDED.data), "
                "purged_at = CASE WHEN agc_payloads.data IS NULL THEN NULL "
                "ELSE agc_payloads.purged_at END, expires_at = EXCLUDED.expires_at",
                (tenant, digest, data, key is not None, expires),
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
