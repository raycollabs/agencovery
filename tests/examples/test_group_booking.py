import json
import os
import subprocess
import sys
import time
from pathlib import Path

from examples.group_booking.ledger import GroupLedger
from examples.group_booking.worker import REVISION, TENANT

from agencovery.model import digest_of
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

REPO = Path(__file__).resolve().parents[2]


def start(root: Path, worker: str, *extra: str) -> subprocess.Popen[bytes]:
    # Sample: Start W1 with --wait-for-kill. Its log is W1.log.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(REPO), str(REPO / "src")])
    command = [sys.executable, "-m", "examples.group_booking.worker", "--root", str(root)]
    with (root / f"{worker}.log").open("ab") as log:
        return subprocess.Popen(  # noqa: S603
            [*command, "--worker", worker, *extra], cwd=REPO, env=env, stdout=log, stderr=log
        )


class TestGroupBooking:
    def test_killed_worker_does_not_book_a_group_again(self, tmp_path: Path) -> None:
        # Sample: Kill W1 after the booking of group-2. W2 finishes. Get 1500 bookings, 3 sends.
        store = SqliteStore(str(tmp_path / "agc.db"), clock=FileClock(tmp_path / "clock"))
        store.create_run(
            tenant=TENANT,
            request_key="BATCH-9",
            spec_digest=digest_of("S-GROUP"),
            pins={},
            code_revision=REVISION,
            max_micro_usd=0,
            requester="U-ANA",
            principal="agent-booking",
        )
        store.close()
        first = start(tmp_path, "W1", "--wait-for-kill")
        try:
            deadline = time.monotonic() + 60
            while not (tmp_path / "marker").exists():
                assert first.poll() is None, (tmp_path / "W1.log").read_text()
                assert time.monotonic() < deadline, "no marker"
                time.sleep(0.02)
        finally:
            first.kill()
            first.wait(timeout=10)
        FileClock(tmp_path / "clock").advance(31)
        assert start(tmp_path, "W2").wait(timeout=60) == 0, (tmp_path / "W2.log").read_text()
        found = json.loads((tmp_path / "W2.json").read_text(encoding="ascii"))
        assert found == [["CONFIRMED", {"BOOKED": 500}]] * 3
        ledger = GroupLedger(tmp_path / "ledger.db")
        assert (ledger.count("booking"), ledger.count("send")) == (1500, 3)
