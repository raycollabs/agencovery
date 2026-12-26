"""In-process booking ledger on one SQLite file."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def book_in_child(path: str, key: str, lot: str) -> None:
    # Sample: Book lot-1 with key B-77:lot-1. A second process gets the same booking id.
    broker = FakeBroker(path, keys_supported=True)
    broker.book(key=key, lot=lot, shares=100, tenant="T-ACME")


class FakeBroker:
    def __init__(self, path: str | Path, *, keys_supported: bool) -> None:
        # Sample: Turn keys on. Book lot-1 of 100 shares with key B-77:lot-1. One row is stored.
        self._path = str(path)
        self._keys = keys_supported
        with self._connect() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS booking ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "idempotency_key TEXT, lot TEXT NOT NULL, "
                "shares INTEGER NOT NULL, tenant TEXT NOT NULL)"
            )
            if keys_supported:
                con.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS booking_key ON booking(idempotency_key)"
                )

    def book(self, *, key: str, lot: str, shares: int, tenant: str) -> int:
        # Sample: Book B-77:lot-1 two times with keys on. The second call returns the first id.
        con = self._connect()
        try:
            return self._book_locked(con, key=key, lot=lot, shares=shares, tenant=tenant)
        finally:
            con.close()

    def _book_locked(
        self,
        con: sqlite3.Connection,
        *,
        key: str,
        lot: str,
        shares: int,
        tenant: str,
    ) -> int:
        try:
            con.execute("BEGIN IMMEDIATE")
            if self._keys:
                found = self._select_id(con, key)
                if found is not None:
                    con.execute("COMMIT")
                    return found
            cur = con.execute(
                "INSERT INTO booking (idempotency_key, lot, shares, tenant) VALUES (?, ?, ?, ?)",
                (key, lot, shares, tenant),
            )
            booking_id = int(cur.lastrowid or 0)
            con.execute("COMMIT")
        except sqlite3.IntegrityError:
            self._rollback(con)
            if not self._keys:
                raise
            con.execute("BEGIN IMMEDIATE")
            found = self._select_id(con, key)
            con.execute("COMMIT")
            if found is None:
                raise
            return found
        except BaseException:
            self._rollback(con)
            raise
        else:
            return booking_id

    def _select_id(self, con: sqlite3.Connection, key: str) -> int | None:
        found = con.execute(
            "SELECT id FROM booking WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
        if found is None:
            return None
        return int(found[0])

    def _rollback(self, con: sqlite3.Connection) -> None:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            return

    def probe(self, key: str) -> dict[str, object] | None:
        # Sample: Probe B-77:lot-1. Get the booking. Probe B-77:missing. Get None.
        con = self._connect()
        try:
            row = con.execute(
                "SELECT id, idempotency_key, lot, shares, tenant "
                "FROM booking WHERE idempotency_key = ?",
                (key,),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        return {
            "id": int(row[0]),
            "key": row[1],
            "lot": row[2],
            "shares": int(row[3]),
            "tenant": row[4],
        }

    def row_count(self) -> int:
        # Sample: Book lot-1 and lot-2 with keys off. row_count returns 2.
        con = self._connect()
        try:
            row = con.execute("SELECT COUNT(*) FROM booking").fetchone()
        finally:
            con.close()
        return int(row[0] if row is not None else 0)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        con.execute("PRAGMA busy_timeout = 5000")
        return con
