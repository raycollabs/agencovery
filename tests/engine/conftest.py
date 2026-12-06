import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agencovery.testing.tamper import TamperMemoryStore, TamperSqliteStore


@pytest.fixture
def work() -> Iterator[Path]:
    # Sample: Get an empty folder. Write booking.md in it. The folder goes away after the test.
    with tempfile.TemporaryDirectory(prefix="agc-engine-") as name:
        yield Path(name)


@pytest.fixture(params=["memory", "sqlite"], autouse=True)
def store_kind(request: pytest.FixtureRequest, work: Path) -> Iterator[str]:
    # Sample: Run test_same_key_returns_the_stored_receipt on memory and on a SQLite file.
    import engine_support

    kind: str = request.param
    original = engine_support.MemoryStore
    opened: list[Any] = []

    def make(clock: Any) -> Any:
        if kind == "memory":
            return TamperMemoryStore(clock=clock)
        store = TamperSqliteStore(str(work / f"agc-{len(opened)}.db"), clock=clock)
        opened.append(store)
        return store

    engine_support.MemoryStore = make  # type: ignore[assignment,misc]
    try:
        yield kind
    finally:
        engine_support.MemoryStore = original  # type: ignore[misc]
        for store in opened:
            store.close()
