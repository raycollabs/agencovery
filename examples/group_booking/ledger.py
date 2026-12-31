"""Booking ledger that accepts one group of trades in one transaction."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

DDL = """
CREATE TABLE IF NOT EXISTS booking (
    trade_ref TEXT PRIMARY KEY, account_id INTEGER NOT NULL,
    security TEXT NOT NULL, quantity INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reply (group_key TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS send (id INTEGER PRIMARY KEY, group_key TEXT NOT NULL);
"""


def trades(count: int, bad: Sequence[int] = (), start: int = 1) -> list[dict[str, Any]]:
    # Sample: Ask for 500 trades with bad row 7. T-0000007 has quantity -5. The others have 100.
    return [
        {
            "key": f"T-{number:07d}",
            "account_id": 22214,
            "security": "IBM",
            "side": "Buy",
            "quantity": -5 if number - start + 1 in bad else 100,
        }
        for number in range(start, start + count)
    ]


class GroupLedger:
    def __init__(self, path: str | Path) -> None:
        # Sample: Open ledger.db. It has 0 bookings, 0 replies and 0 sends.
        self.path = str(path)
        with closing(self._connect()) as con:
            con.executescript(DDL)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    def book(self, group_key: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        # Sample: Book 500 rows with bad row 7. Get 499 BOOKED and 1 REJECTED in one transaction.
        with closing(self._connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("INSERT INTO send (group_key) VALUES (?)", (group_key,))
            results = []
            for row in rows:
                state, reason = "BOOKED", ""
                if int(row["quantity"]) <= 0:
                    state, reason = "REJECTED", "quantity must be more than 0"
                else:
                    con.execute(
                        "INSERT INTO booking VALUES (?, ?, ?, ?)",
                        (row["key"], row["account_id"], row["security"], row["quantity"]),
                    )
                results.append({"key": row["key"], "state": state, "reason": reason})
            body = {"rows": results}
            con.execute("INSERT INTO reply VALUES (?, ?)", (group_key, json.dumps(body)))
            con.execute("COMMIT")
        return body

    def find(self, group_key: str) -> dict[str, Any] | None:
        # Sample: Find the group after a lost receipt. Get its 500 stored row results.
        with closing(self._connect()) as con:
            row = con.execute("SELECT body FROM reply WHERE group_key = ?", (group_key,)).fetchone()
        return None if row is None else dict(json.loads(row[0]))

    def count(self, table: str) -> int:
        # Sample: Count "booking" after one group with a bad row. Get 499. Count "send". Get 1.
        if table not in ("booking", "send"):
            raise ValueError(table)
        with closing(self._connect()) as con:
            found = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608
        return int(found[0])
