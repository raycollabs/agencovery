from __future__ import annotations

from collections.abc import Iterator

import pytest

from agencovery.testing.contract import StoreContractCases
from agencovery.testing.harness import StoreHarness


@pytest.fixture
def sqlite_harness() -> Iterator[StoreHarness]:
    from sqlite_harness import SqliteHarness

    harness = SqliteHarness()
    yield harness
    harness.close()


class TestSqliteStoreContract(StoreContractCases):
    @pytest.fixture(autouse=True)
    def _bind(self, sqlite_harness: StoreHarness) -> None:
        self.harness = sqlite_harness
