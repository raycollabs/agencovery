from __future__ import annotations

import multiprocessing
import time
from pathlib import Path

import pytest
from bench.fake_broker import FakeBroker
from bench.kill_matrix import kill_process
from lg_helpers import graph_worker

from agencovery.model import digest_of
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

pytest.importorskip("langgraph", reason="langgraph is not installed (extra langgraph)")


def run_pair(folder: Path, stop_at: str) -> tuple[str, str]:
    # Sample: W1 stops at a point and dies. W2 runs on. Get the hold marker and the W2 result.
    clock = FileClock(folder / "clock.txt")
    store = SqliteStore(str(folder / "agc.db"), clock=clock)
    store.create_run(
        tenant="T-ACME",
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision="rev-a1",
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    store.close()
    context = multiprocessing.get_context("spawn")
    one = context.Process(target=graph_worker, args=(str(folder), "W1", stop_at))
    one.start()
    deadline = time.monotonic() + 90
    while not (folder / "W1.hold").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not (folder / "W1.hold").exists():
        raise AssertionError("W1 did not reach the stop point")
    kill_process(one)
    clock.advance(31)
    two = context.Process(target=graph_worker, args=(str(folder), "W2", stop_at))
    two.start()
    two.join(90)
    held = (folder / "W1.hold").read_text(encoding="ascii")
    return held, (folder / "W2.result").read_text(encoding="ascii")


class LangGraphKillTests:
    def test_kill_after_lot_1_before_the_checkpoint_gives_one_booking_for_each_lot(
        self, tmp_path: Path
    ) -> None:
        # Sample: W1 books lot-1, dies before a checkpoint. W2 skips lot-1, books lot-2. 2 rows.
        held, answer = run_pair(tmp_path, "after-lot-1")
        assert held == "after-lot-1"
        assert answer == "lot-1,lot-2"
        assert FakeBroker(tmp_path / "broker.db", keys_supported=True).row_count() == 2

    def test_kill_before_lot_2_restores_the_graph_state_and_books_lot_2_once(
        self, tmp_path: Path
    ) -> None:
        # Sample: W1 books lot-1, takes a checkpoint, dies. W2 restores next=1, books lot-2. 2 rows.
        held, answer = run_pair(tmp_path, "before-lot-2")
        assert held == "before-lot-2"
        assert answer == "lot-1,lot-2"
        assert FakeBroker(tmp_path / "broker.db", keys_supported=True).row_count() == 2
