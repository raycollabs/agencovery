import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from bench.fake_broker import FakeBroker
from examples.build_steps.worker import SOURCE, STEPS, TENANT, create_build, open_store

from agencovery.model import EventKind, RunState
from agencovery.testing.clock import FileClock

REPO = Path(__file__).resolve().parents[2]


def start(root: Path, worker: str, stop_at: str = "") -> subprocess.Popen[bytes]:
    # Sample: Start W1 with stop point "code:inside". Its log is W1.log.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(REPO), str(REPO / "src")])
    command = [sys.executable, "-m", "examples.build_steps.worker", "--root", str(root)]
    command += ["--worker", worker, "--stop-at", stop_at]
    with (root / f"{worker}.log").open("ab") as log:
        return subprocess.Popen(command, cwd=REPO, env=env, stdout=log, stderr=log)  # noqa: S603


def kill_and_continue(root: Path, stop_at: str) -> dict[str, object]:
    # Sample: Kill W1 at "test:inside". Move the clock 31 s. W2 finishes. Read what occurred.
    store = open_store(root)
    run_id = create_build(store)
    first = start(root, "W1", stop_at)
    try:
        deadline = time.monotonic() + 60
        while not (root / "stopped").exists():
            assert first.poll() is None, (root / "W1.log").read_text()
            assert time.monotonic() < deadline, "no stop marker"
            time.sleep(0.02)
    finally:
        first.kill()
        first.wait(timeout=10)
    FileClock(root / "clock").advance(31)
    second = start(root, "W2")
    assert second.wait(timeout=60) == 0, (root / "W2.log").read_text()
    events = store.read_events(run_id, tenant=TENANT)
    found = {
        "state": store.get_run(run_id, tenant=TENANT).state,
        "generation": store.get_run(run_id, tenant=TENANT).generation,
        "checkpoints": sum(e.kind == EventKind.CHECKPOINT for e in events),
        "target_rows": FakeBroker(root / "target.db", keys_supported=True).row_count(),
        "source": (root / "booking.py").read_text(encoding="ascii"),
        "calls": (root / "calls.log").read_text(encoding="ascii").split(),
    }
    store.close()
    return found


class TestBuildSteps:
    @pytest.mark.parametrize("moment", ["inside", "after"])
    def test_build_continues_at_each_step(self, tmp_path: Path, moment: str) -> None:
        # Sample: Kill the build at steps 1 to 6. Each time get 6 finished steps, 1 test, 1 commit.
        roots = {name: tmp_path / name for name in STEPS}
        for root in roots.values():
            root.mkdir()
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {
                name: pool.submit(kill_and_continue, root, f"{name}:{moment}")
                for name, root in roots.items()
            }
            found = {name: job.result() for name, job in jobs.items()}
        for name, item in found.items():
            repeated = [name] if moment == "inside" else []
            assert item["state"] == RunState.SUCCEEDED, name
            assert item["generation"] == 2, name
            assert item["checkpoints"] == 6, name
            assert item["target_rows"] == 2, name
            assert item["source"] == SOURCE, name
            assert sorted(item["calls"]) == sorted([*STEPS, *repeated]), name
