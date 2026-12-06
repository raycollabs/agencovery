from __future__ import annotations

from collections.abc import Iterator

import pytest

from agencovery.testing.contract import StoreContractCases
from agencovery.testing.harness import StoreHarness

psycopg = pytest.importorskip("psycopg", reason="psycopg is not installed (extra postgres)")

from postgres_harness import DSN_VARIABLE, PostgresHarness, pg_dsn, require_server  # noqa: E402

pytestmark = pytest.mark.postgres


@pytest.fixture
def postgres_harness() -> Iterator[StoreHarness]:
    dsn = pg_dsn()
    if dsn is None:
        pytest.skip(f"set {DSN_VARIABLE} to run the PostgreSQL tests")
    require_server(dsn)
    harness = PostgresHarness(dsn)
    yield harness
    harness.close()


class TestPostgresStoreContract(StoreContractCases):
    @pytest.fixture(autouse=True)
    def _bind(self, postgres_harness: StoreHarness) -> None:
        self.harness = postgres_harness
