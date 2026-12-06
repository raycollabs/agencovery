from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from agencovery.store.memory import MemoryStore
from agencovery.store.sqlite import SqliteStore
from agencovery.store.sqlite.migrate import MIGRATIONS, _statements

EVENT_TRIGGERS = ("events_no_update", "events_no_delete")
UPDATE_EFFECT = "UPDATE effects SET {} WHERE run_id = ? AND effect_key = ? AND attempt = ?"


def column_value(value: Any) -> Any:
    # Sample: Enum Reservation.HELD gives "HELD". The number 7 stays 7. True gives 1.
    if isinstance(value, bool):
        return int(value)
    return getattr(value, "value", value)


class TamperMemoryStore(MemoryStore):
    def change_effect(self, run_id: str, effect_key: str, attempt: int, **fields: Any) -> None:
        # Sample: Set charged_micro_usd of lot-1 attempt 1 to 7. read_effects returns 7.
        with self._lock:
            rows = self._runs[run_id].effects
            rows[(effect_key, attempt)] = replace(rows[(effect_key, attempt)], **fields)

    def change_payload(self, tenant: str, digest: str, data: bytes | None) -> None:
        # Sample: Set the bytes of digest D1 to b"changed". get_payload then reads them.
        with self._lock:
            self._payloads[(tenant, digest)] = data

    def clear_payloads(self) -> None:
        # Sample: Remove all payload bytes. get_payload of the state of C1 raises NOT_FOUND.
        with self._lock:
            self._payloads.clear()

    def change_event_body(self, run_id: str, seq: int, body: dict[str, Any]) -> None:
        # Sample: Set the body of event 3 to {"x": 1}. verify_chain raises CHAIN_BROKEN at seq 3.
        with self._lock:
            events = self._runs[run_id].events
            events[seq - 1] = replace(events[seq - 1], body=body)


class TamperSqliteStore(SqliteStore):
    def change_effect(self, run_id: str, effect_key: str, attempt: int, **fields: Any) -> None:
        # Sample: Set charged_micro_usd of lot-1 attempt 1 to 7. The row in the file holds 7.
        names = sorted(fields)
        sql = UPDATE_EFFECT.format(", ".join(f"{name} = ?" for name in names))
        values = [column_value(fields[name]) for name in names]
        with self._lock:
            self._conn.execute(sql, (*values, run_id, effect_key, attempt))

    def change_payload(self, tenant: str, digest: str, data: bytes | None) -> None:
        # Sample: Set the bytes of digest D1 to b"changed". get_payload then reads them.
        with self._lock:
            self._conn.execute(
                "UPDATE payloads SET data = ? WHERE tenant = ? AND digest = ?",
                (data, tenant, digest),
            )

    def clear_payloads(self) -> None:
        # Sample: Remove all payload bytes. get_payload of the state of C1 raises NOT_FOUND.
        with self._lock:
            self._conn.execute("DELETE FROM payloads")

    def change_event_body(self, run_id: str, seq: int, body: dict[str, Any]) -> None:
        # Sample: Set the body of event 3 to {"x": 1}. verify_chain raises CHAIN_BROKEN at seq 3.
        script = (MIGRATIONS / "0002_immutable.sql").read_text(encoding="utf-8")
        text = json.dumps(body, sort_keys=True, separators=(",", ":"))
        with self._lock:
            for name in EVENT_TRIGGERS:
                self._conn.execute(f"DROP TRIGGER {name}")
            try:
                self._conn.execute(
                    "UPDATE events SET body = ? WHERE run_id = ? AND seq = ?", (text, run_id, seq)
                )
            finally:
                for part in _statements(script):
                    if any(name in part for name in EVENT_TRIGGERS):
                        self._conn.execute(part)
