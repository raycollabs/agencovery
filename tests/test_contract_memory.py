from __future__ import annotations

import pytest

from agencovery.testing.contract import StoreContractCases
from agencovery.testing.harness import StoreHarness


class TestMemoryStoreContract(StoreContractCases):
    @pytest.fixture(autouse=True)
    def _bind(self, memory_harness: StoreHarness) -> None:
        self.harness = memory_harness
