from __future__ import annotations

import multiprocessing
import time
from pathlib import Path

from bench.kill_matrix import kill_process
from helpers import timer_worker

from agencovery.engine.recovery import recover
from agencovery.engine.waits import fire_due, read_waits
from agencovery.model import RunState, digest_of
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock


class WaitKillTests:
    def test_timer_set_before_a_real_kill_fires_one_time_after_recovery(
        self, tmp_path: Path
    ) -> None:
        # Sample: W1 sets T-1 for +60 s and dies. At +61 s fire twice. One TIMER_FIRED. W2 runs.
        clock = FileClock(tmp_path / "clock.txt")
        store = SqliteStore(str(tmp_path / "agc.db"), clock=clock)
        run_id = store.create_run(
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
        child = context.Process(target=timer_worker, args=(str(tmp_path), "W1", 60))
        child.start()
        deadline = time.monotonic() + 60
        while not (tmp_path / "W1.set").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (tmp_path / "W1.set").exists()
        kill_process(child)
        reopened = SqliteStore(str(tmp_path / "agc.db"), clock=clock)
        assert fire_due(reopened).fired == []
        clock.advance(61)
        assert fire_due(reopened).fired == [(run_id, "T-1")]
        assert fire_due(reopened).fired == []
        result = recover(reopened, tenant="T-ACME", worker="W2", code_revisions=["rev-a1"])
        assert result is not None and result.run.state == RunState.RUNNING
        _, timers = read_waits(reopened, run_id, tenant="T-ACME")
        assert timers["T-1"].fired
        kinds = [e.kind for e in reopened.read_events(run_id, tenant="T-ACME")]
        assert kinds.count("TIMER_FIRED") == 1
        reopened.close()
