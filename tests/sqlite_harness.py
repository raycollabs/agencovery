from __future__ import annotations

import shutil
import tempfile
from datetime import UTC, datetime
from typing import Any

from agencovery.store.sqlite import SqliteStore
from agencovery.store.sqlite.migrate import MIGRATIONS, _statements
from memory_harness import MemoryHarness


class TamperSqliteStore(SqliteStore):
    def _unguarded(self, statement: str, params: tuple[Any, ...]) -> None:
        # Sample: Drop the 4 triggers. Run one UPDATE on events. Make the 4 triggers again.
        script = (MIGRATIONS / "0002_immutable.sql").read_text(encoding="utf-8")
        for name in (
            "events_no_update",
            "events_no_delete",
            "checkpoints_no_update",
            "checkpoints_no_delete",
        ):
            self._conn.execute(f"DROP TRIGGER {name}")
        try:
            self._conn.execute(statement, params)
        finally:
            for part in _statements(script):
                self._conn.execute(part)

    # Sample: Change the body of event 3 of R-TRADE-0042 in the file. Verify. Get CHAIN_BROKEN at 3.
    def change_body(self, run_id: str, seq: int, body: dict[str, Any]) -> None:
        with self._lock:
            self._unguarded(
                "UPDATE events SET body = ? WHERE run_id = ? AND seq = ?",
                ('{"tampered":true}', run_id, seq),
            )

    def change_version(self, run_id: str, seq: int, version: int) -> None:
        # Sample: Set v of event 3 to 2 in the file. Verify. Get CHAIN_BROKEN at 3.
        with self._lock:
            self._unguarded(
                "UPDATE events SET v = ? WHERE run_id = ? AND seq = ?", (version, run_id, seq)
            )

    def remove_last_event(self, run_id: str) -> None:
        # Sample: Delete the last event row of R-TRADE-0042. Verify. Get CHAIN_BROKEN.
        with self._lock:
            self._unguarded(
                "DELETE FROM events WHERE run_id = ? AND seq = "
                "(SELECT MAX(seq) FROM events WHERE run_id = ?)",
                (run_id, run_id),
            )

    def purge_audit_rows(self) -> list[dict[str, Any]]:
        # Sample: Purge 1 payload. Read the audit table. Get 1 row.
        with self._lock:
            rows = self._conn.execute("SELECT tenant, digest, actor, reason FROM purge_audit")
            return [
                dict(zip(("tenant", "digest", "actor", "reason"), r, strict=True)) for r in rows
            ]


class SqliteHarness(MemoryHarness):
    # Sample: Wrap SqliteStore on a temporary file with a fake clock at 10:00:00.
    def __init__(self) -> None:
        self._folder = tempfile.mkdtemp(prefix="agc-sqlite-")
        self._now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
        self._store = TamperSqliteStore(f"{self._folder}/agc.db", clock=lambda: self._now)
        self._ids: dict[str, str] = {}
        self._tenants: dict[str, str] = {}

    def close(self) -> None:
        # Sample: Close the connection and delete the temporary folder.
        self._store.close()
        shutil.rmtree(self._folder, ignore_errors=True)

    def reset(self) -> None:
        # Sample: Drop R-TRADE-0042. Start a new file with the clock at 10:00:00.
        self.close()
        self.__init__()  # type: ignore[misc]
