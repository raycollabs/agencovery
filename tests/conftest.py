from __future__ import annotations

import importlib
from collections.abc import Iterator

import pytest

from agencovery.testing.harness import StoreHarness


def require(module: str) -> None:
    # Sample: Import agencovery.store.memory before I1 merges. Mark the test NOT_BUILT:store.memory.
    try:
        importlib.import_module(module)
    except ImportError:
        pytest.xfail(f"NOT_BUILT:{module}")


@pytest.fixture
def memory_harness() -> Iterator[StoreHarness]:
    require("agencovery.store.memory")
    from memory_harness import MemoryHarness

    yield MemoryHarness()


WAITS: dict[str, str] = {}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Sample: Mark the sweep case xfail WAITS_I1:M-01. It passes as XPASS after the user answers.
    for item in items:
        name = getattr(item, "originalname", item.name)
        if name in WAITS:
            item.add_marker(pytest.mark.xfail(reason=WAITS[name], strict=False))
