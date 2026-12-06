from __future__ import annotations

import multiprocessing
import time
from pathlib import Path

from bench.fake_broker import FakeBroker
from bench.kill_matrix import kill_process
from helpers import redactor_worker

from agencovery.model import digest_of
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

PIN_A = "acct-pin-778899"
PIN_B = "acct-pin-000111"


def run_pair(folder: Path, first: list[str], second: list[str]) -> str:
    # Sample: W1 books lot-1 and dies. W2 has other settings and repeats lot-1. Get W2 result text.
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
    one = context.Process(target=redactor_worker, args=(str(folder), "W1", first))
    one.start()
    deadline = time.monotonic() + 60
    while not (folder / "W1.booked").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert (folder / "W1.booked").exists()
    kill_process(one)
    clock.advance(31)
    two = context.Process(target=redactor_worker, args=(str(folder), "W2", second))
    two.start()
    two.join(60)
    return (folder / "W2.result").read_text(encoding="ascii")


class RedactorKillTests:
    def test_other_known_value_after_a_real_kill_gives_no_second_booking(
        self, tmp_path: Path
    ) -> None:
        # Sample: W1 knows PIN A and dies after lot-1. W2 knows PIN B. W2 is refused. 1 row.
        answer = run_pair(tmp_path, [PIN_A], [PIN_B])
        assert answer == "BAD_ARGUMENT redactor"
        assert FakeBroker(tmp_path / "broker.db", keys_supported=True).row_count() == 1

    def test_same_redactor_after_a_real_kill_gives_one_booking(self, tmp_path: Path) -> None:
        # Sample: W1 and W2 know PIN A. W1 dies after lot-1. W2 repeats lot-1. 1 row.
        answer = run_pair(tmp_path, [PIN_A], [PIN_A])
        assert answer == "ok"
        assert FakeBroker(tmp_path / "broker.db", keys_supported=True).row_count() == 1
