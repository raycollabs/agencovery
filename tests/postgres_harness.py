from __future__ import annotations

import itertools
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agencovery.model.digest import rfc3339
from agencovery.store.postgres import PostgresStore
from memory_harness import MemoryHarness

DSN_VARIABLE = "AGENCOVERY_TEST_PG_DSN"
_numbers = itertools.count(1)


def pg_dsn() -> str | None:
    # Sample: Read AGENCOVERY_TEST_PG_DSN with no value. Get None. The tests skip.
    return os.environ.get(DSN_VARIABLE) or None


def require_server(dsn: str) -> None:
    # Sample: The DSN is set and the server is down. Fail the test. Do not skip it.
    try:
        psycopg.connect(dsn, connect_timeout=5).close()
    except psycopg.OperationalError as error:
        pytest.fail(
            f"{DSN_VARIABLE} is set but the server is not reachable: {type(error).__name__}"
        )


class PostgresHarness(MemoryHarness):
    # Sample: Wrap PostgresStore in a new schema. Map each AgencoveryError to a ContractError.
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._offset = 0
        self._schema = f"agc_t{os.getpid()}_{next(_numbers)}"
        self._admin = psycopg.connect(dsn, autocommit=True)
        self._admin.execute(f"CREATE SCHEMA {self._schema}")
        self._admin.execute(f"SET search_path = {self._schema}")
        self._store = PostgresStore(dsn, schema=self._schema, clock_shift=lambda: self._offset)  # type: ignore[assignment]
        self._ids: dict[str, str] = {}
        self._tenants: dict[str, str] = {}

    def reset(self) -> None:
        # Sample: Drop the schema of R-TRADE-0042 and its events. Start empty with no clock shift.
        self.close()
        self.__init__(self._dsn)  # type: ignore[misc]

    def close(self) -> None:
        self._store.close()
        self._admin.execute(f"DROP SCHEMA IF EXISTS {self._schema} CASCADE")
        self._admin.close()

    def advance_clock(self, seconds: int) -> None:
        # Sample: Advance the clock 31 s. The lease of 30 s ends.
        self._offset += seconds

    def _store_time(self, seconds: int) -> str:
        # Sample: Store clock is the DB clock plus the shift. Add 60 s. Get a time 60 s ahead.
        return rfc3339(datetime.now(UTC) + timedelta(seconds=self._offset + seconds))

    def _tamper(self, sql: str, params: tuple[Any, ...]) -> None:
        # Sample: Change event 3 as a superuser with triggers off. The guards refuse a normal role.
        with self._admin.transaction():
            self._admin.execute("SET LOCAL session_replication_role = replica")
            self._admin.execute(sql, params)

    def tamper_event(self, run_id: str, seq: int) -> None:
        self._tamper(
            "UPDATE agc_events SET body_text = %s WHERE run_id = %s AND seq = %s",
            ('{"tampered":true}', self._sid(run_id), seq),
        )

    def tamper_version(self, run_id: str, seq: int) -> None:
        self._tamper(
            "UPDATE agc_events SET v = 2 WHERE run_id = %s AND seq = %s", (self._sid(run_id), seq)
        )

    def drop_last_event(self, run_id: str) -> None:
        self._tamper(
            "DELETE FROM agc_events WHERE run_id = %s AND seq = "
            "(SELECT max(seq) FROM agc_events WHERE run_id = %s)",
            (self._sid(run_id), self._sid(run_id)),
        )

    def purge_audit_count(self) -> int:
        # Sample: Purge 1 payload. Read the audit rows of the schema. Get 1.
        row = self._admin.execute("SELECT count(*) FROM agc_purge_audit").fetchone()
        return int(row[0]) if row else 0
