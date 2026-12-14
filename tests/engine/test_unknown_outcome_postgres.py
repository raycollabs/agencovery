import os
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from engine_support import CAP, PRINCIPAL, REQUESTER, REV, TENANT, Env
from test_unknown_outcome import TestModelReserve as ModelBase
from test_unknown_outcome import TestUnknownOutcome as Base

from agencovery.model import RecoveryPolicy, digest_of
from agencovery.store.postgres import PostgresStore

DSN = os.environ.get("AGENCOVERY_TEST_PG_DSN")


class PgClock:
    def __init__(self) -> None:
        # Sample: Start with offset 0. Advance 31 s. The store clock moves 31 s.
        self.offset = 0

    def advance(self, seconds: int) -> None:
        self.offset += seconds


@pytest.fixture
def store_kind() -> str:
    # Sample: Replace the memory and SQLite parameters. This module runs on PostgreSQL only.
    return "postgres"


class PgSchema:
    @pytest.fixture(autouse=True)
    def schema(self) -> Iterator[None]:
        import psycopg

        assert DSN is not None
        self.name = f"agc_uo{os.getpid()}_{datetime.now(UTC):%H%M%S%f}"
        admin = psycopg.connect(DSN, autocommit=True)
        admin.execute(f"CREATE SCHEMA {self.name}")
        self.stores: list[PostgresStore] = []
        yield
        for store in self.stores:
            store.close()
        admin.execute(f"DROP SCHEMA IF EXISTS {self.name} CASCADE")
        admin.close()

    def new_env(self) -> Env:
        # Sample: Open a PostgreSQL schema. Create run B-77. Get an Env with a store clock shift.
        assert DSN is not None
        clock = PgClock()
        store = PostgresStore(DSN, schema=self.name, clock_shift=lambda: clock.offset)
        self.stores.append(store)
        run_id = store.create_run(
            tenant=TENANT,
            request_key="B-77",
            spec_digest=digest_of("S-TRADE-CASH"),
            pins={"model": "m-1"},
            code_revision=REV,
            max_micro_usd=CAP,
            requester=REQUESTER,
            principal=PRINCIPAL,
            recovery_policy=RecoveryPolicy.ON,
            max_resumes=3,
        )
        return Env(store, clock, run_id)  # type: ignore[arg-type]


@pytest.mark.skipif(DSN is None, reason="AGENCOVERY_TEST_PG_DSN is not set")
class TestUnknownOutcomePostgres(PgSchema, Base):
    pass


@pytest.mark.skipif(DSN is None, reason="AGENCOVERY_TEST_PG_DSN is not set")
class TestModelReservePostgres(PgSchema, ModelBase):
    pass
