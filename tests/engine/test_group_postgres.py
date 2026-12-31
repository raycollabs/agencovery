import pytest
from test_group import TestGroup as Base
from test_unknown_outcome_postgres import DSN, PgSchema, store_kind

__all__ = ["store_kind"]


@pytest.mark.skipif(DSN is None, reason="AGENCOVERY_TEST_PG_DSN is not set")
class TestGroupPostgres(PgSchema, Base):
    pass
