import sqlite3
from typing import Any

from agencovery.model import CacheEntry
from agencovery.store.memory import _Run
from agencovery.store.memory_cache import CacheRow
from agencovery.store.sqlite.rows import Snapshot, load_run


class Session:
    # Sample: Open a session. Load R-TRADE-0042 once. Read it twice. Get the same object.
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.runs: dict[str, _Run] = {}
        self.snaps: dict[str, Snapshot | None] = {}

    def load(self, run_id: str) -> _Run | None:
        if run_id in self.runs:
            return self.runs[run_id]
        found = load_run(self.conn, run_id)
        if found is None:
            return None
        self.runs[run_id], self.snaps[run_id] = found
        return found[0]


class SessionRef:
    session: Session | None = None

    def need(self) -> Session:
        assert self.session is not None  # noqa: S101
        return self.session


class RunMap(dict[str, _Run]):
    # Sample: Ask for R-TRADE-0042 in a session. Load its rows. Ask again. Use the loaded object.
    def __init__(self, ref: SessionRef) -> None:
        super().__init__()
        self._ref = ref

    def get(self, key: str, default: Any = None) -> Any:
        found = self._ref.need().load(key)
        return default if found is None else found

    def __getitem__(self, key: str) -> _Run:
        found = self._ref.need().load(key)
        if found is None:
            raise KeyError(key)
        return found

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and self._ref.need().load(key) is not None

    def __setitem__(self, key: str, value: _Run) -> None:
        session = self._ref.need()
        session.runs[key] = value
        session.snaps[key] = None

    def values(self) -> Any:
        # Sample: Ask for all runs. Load each run that is not ended. Skip ended runs.
        session = self._ref.need()
        ids = session.conn.execute(
            "SELECT run_id FROM runs "
            "WHERE state NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST')"
        ).fetchall()
        for (run_id,) in ids:
            session.load(run_id)
        return list(session.runs.values())


class RequestMap(dict[tuple[str, str], str]):
    # Sample: Ask for (T-ACME, trade-0042). Get its run ID. Ask for an unknown key. Get none.
    def __init__(self, ref: SessionRef) -> None:
        super().__init__()
        self._ref = ref

    def get(self, key: tuple[str, str], default: Any = None) -> Any:
        row = (
            self._ref.need()
            .conn.execute("SELECT run_id FROM runs WHERE tenant = ? AND request_key = ?", key)
            .fetchone()
        )
        return default if row is None else row[0]

    def __setitem__(self, key: tuple[str, str], value: str) -> None:
        return None


class PayloadMap(dict[tuple[str, str], "bytes | None"]):
    # Sample: Put 16 bytes for T-ACME. Purge them. Read none. The key stays in the map.
    def __init__(self, ref: SessionRef) -> None:
        super().__init__()
        self._ref = ref

    def _row(self, key: tuple[str, str]) -> Any:
        sql = "SELECT data FROM payloads WHERE tenant = ? AND digest = ?"
        return self._ref.need().conn.execute(sql, key).fetchone()

    def __contains__(self, key: object) -> bool:
        return isinstance(key, tuple) and self._row(key) is not None

    def __getitem__(self, key: tuple[str, str]) -> bytes | None:
        row = self._row(key)
        if row is None:
            raise KeyError(key)
        return None if row[0] is None else bytes(row[0])

    def get(self, key: tuple[str, str], default: Any = None) -> Any:
        row = self._row(key)
        if row is None:
            return default
        return None if row[0] is None else bytes(row[0])

    def __setitem__(self, key: tuple[str, str], value: bytes | None) -> None:
        self._ref.need().conn.execute(
            "INSERT INTO payloads (tenant, digest, data) VALUES (?, ?, ?) "
            "ON CONFLICT (tenant, digest) DO UPDATE SET data = excluded.data",
            (*key, value),
        )


class ExpiryMap(dict[tuple[str, str], str]):
    # Sample: Set the expiry of DR-7 for T-ACME. Read it. Pop it. Read none.
    def __init__(self, ref: SessionRef) -> None:
        super().__init__()
        self._ref = ref

    def __setitem__(self, key: tuple[str, str], value: str) -> None:
        self._ref.need().conn.execute(
            "UPDATE payloads SET expires_at = ? WHERE tenant = ? AND digest = ?", (value, *key)
        )

    def __delitem__(self, key: tuple[str, str]) -> None:
        self.pop(key, None)

    def pop(self, key: tuple[str, str], default: Any = None) -> Any:
        self._ref.need().conn.execute(
            "UPDATE payloads SET expires_at = NULL WHERE tenant = ? AND digest = ?", key
        )
        return default

    def items(self) -> Any:
        rows = self._ref.need().conn.execute(
            "SELECT tenant, digest, expires_at FROM payloads WHERE expires_at IS NOT NULL"
        )
        return [((str(t), str(d)), str(e)) for t, d, e in rows.fetchall()]


class AuditList(list[dict[str, Any]]):
    # Sample: Append 1 audit row for a purged digest. Read 1 row from the table.
    def __init__(self, ref: SessionRef) -> None:
        super().__init__()
        self._ref = ref

    def append(self, item: dict[str, Any]) -> None:
        self._ref.need().conn.execute(
            "INSERT INTO purge_audit (tenant, digest, actor, reason) VALUES (?, ?, ?, ?)",
            (item["tenant"], item["digest"], item["actor"], item["reason"]),
        )


class CacheMap(dict[tuple[str, str, str], CacheRow]):
    # Sample: Put the entry of P-1. Read it. Revoke it. Read the revoke pair. Put it again. No pair.
    def __init__(self, ref: SessionRef) -> None:
        super().__init__()
        self._ref = ref

    def get(self, key: tuple[str, str, str], default: Any = None) -> Any:
        row = (
            self._ref.need()
            .conn.execute(
                "SELECT request, response, source_run_id, source_seq, entry_digest, revoked_by, "
                "revoked_reason FROM cache_entries "
                "WHERE tenant = ? AND namespace = ? AND key_digest = ?",
                key,
            )
            .fetchone()
        )
        if row is None:
            return default
        entry = CacheEntry(
            key[0], key[1], key[2], bytes(row[0]), bytes(row[1]), row[2], int(row[3]), row[4]
        )
        return CacheRow(entry, None if row[5] is None else (row[5], row[6]))

    def __setitem__(self, key: tuple[str, str, str], value: CacheRow) -> None:
        e = value.entry
        by, reason = value.revoked or (None, None)
        self._ref.need().conn.execute(
            "INSERT OR REPLACE INTO cache_entries (tenant, namespace, key_digest, request, "
            "response, source_run_id, source_seq, entry_digest, revoked_by, revoked_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *key,
                e.request_bytes,
                e.response_bytes,
                e.source_run_id,
                e.source_seq,
                e.entry_digest,
                by,
                reason,
            ),
        )
