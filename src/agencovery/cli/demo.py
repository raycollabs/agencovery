import gc
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from agencovery.model import RunState, digest_of
from agencovery.store.sqlite import SqliteStore

KEY_PREFIXES = ("OPENAI_", "ANTHROPIC_", "DEEPSEEK_")
TENANT = "T-ACME"
REVISION = "rev-a1"
LEASE_SECONDS = 3
MARKER_WAIT_SECONDS = 20.0
WORKER_WAIT_SECONDS = 40.0
Out = Callable[[str], None]


def provider_key_names(env: Mapping[str, str]) -> list[str]:
    # Sample: The env holds MISTRAL_API_KEY="x" and PATH. Get ["MISTRAL_API_KEY"].
    return sorted(
        name
        for name, value in env.items()
        if value != ""
        and (name.upper().endswith("_API_KEY") or name.upper().startswith(KEY_PREFIXES))
    )


def repo_root() -> Path | None:
    # Sample: The package sits in src of a checkout. Get the checkout folder. A wheel gives None.
    root = Path(__file__).resolve().parents[3]
    return root if (root / "examples" / "trade_booking" / "worker.py").is_file() else None


def _spawn(root: Path, work: Path, worker: str, extra: list[str]) -> subprocess.Popen[bytes]:
    # Sample: Start worker W1 in its own process with the log in the work folder.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(root), str(root / "src")])
    command = [
        sys.executable,
        "-m",
        "examples.trade_booking.worker",
        "--root",
        str(work),
        "--worker",
        worker,
        "--lease",
        str(LEASE_SECONDS),
        *extra,
    ]
    with (work / f"{worker}.log").open("wb") as log:
        return subprocess.Popen(command, cwd=root, env=env, stdout=log, stderr=log)  # noqa: S603


def _kill_after_booking(first: subprocess.Popen[bytes], marker: Path) -> bool:
    # Sample: W1 writes the marker after the broker booking. The demo kills W1 at once.
    deadline = time.monotonic() + MARKER_WAIT_SECONDS
    while time.monotonic() < deadline and first.poll() is None:
        if marker.exists():
            first.kill()
            first.wait(timeout=10)
            return True
        time.sleep(0.05)
    if first.poll() is None:
        first.kill()
        first.wait(timeout=10)
    return False


def lots_booked(path: Path) -> dict[str, int]:
    # Sample: The ledger holds one lot-1 row and one lot-2 row. Get {"lot-1": 1, "lot-2": 1}.
    con = sqlite3.connect(str(path))
    try:
        rows = con.execute("SELECT lot, COUNT(*) FROM booking GROUP BY lot").fetchall()
    finally:
        con.close()
    return {str(lot): int(count) for lot, count in rows}


def _report(work: Path, run_id: str, out: Out) -> bool:
    # Sample: Print each event of R-TRADE-0042 and the broker ledger. Check 2 bookings.
    from bench.fake_broker import FakeBroker

    store = SqliteStore(str(work / "agc.db"))
    try:
        run = store.get_run(run_id, tenant=TENANT)
        out("Timeline")
        for event in store.read_events(run_id, tenant=TENANT):
            key = (event.effect_key or "-")[:8]
            out(f"  {event.seq:>3} g{event.generation} {event.kind} {key}")
        out(f"Run state: {run.state.value} after {run.resume_count} resume")
    finally:
        store.close()
    ledger = FakeBroker(work / "broker.db", keys_supported=True)
    out(f"Broker ledger: {ledger.row_count()} bookings")
    ok = run.state == RunState.SUCCEEDED and lots_booked(work / "broker.db") == {
        "lot-1": 1,
        "lot-2": 1,
    }
    out("Result: " + ("2 bookings, not 3. USD 0. No model call." if ok else "FAILED"))
    return ok


def remove_folder(work: Path) -> None:
    # Sample: A killed worker still holds broker.db for 0.2 s. Retry the delete. Then it works.
    gc.collect()
    for _ in range(50):
        shutil.rmtree(work, ignore_errors=True)
        if not work.exists():
            return
        time.sleep(0.1)


def run_demo(out: Out, base: Path | None = None) -> int:
    # Sample: Run the demo. W1 books lot-1 and is killed. W2 finishes. Exit code 0 in 60 s or less.
    # Sample: Set OPENAI_API_KEY. The demo prints an error and returns 2. No folder is made.
    for name in provider_key_names(os.environ):
        out(f"error: the demo refuses to start while {name} is set. Unset it and retry.")
        return 2
    root = repo_root()
    if root is None:
        out("error: the demo needs a source checkout with the examples folder")
        return 2
    started = time.monotonic()
    # Sample: --dir names a folder that does not exist. Make it. Run the demo inside it.
    if base is not None:
        Path(base).mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="agencovery-demo-", dir=base))
    try:
        code = _demo(out, root, work)
    finally:
        remove_folder(work)
    out(f"Time: {time.monotonic() - started:.1f} s")
    return code


def _demo(out: Out, root: Path, work: Path) -> int:
    # Sample: Make the run. Start W1. Kill it after lot-1. Start W2. Print the timeline.
    store = SqliteStore(str(work / "agc.db"))
    run_id = store.create_run(
        tenant=TENANT,
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "scripted"},
        code_revision=REVISION,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    store.close()
    out(f"Demo folder: {work} (lease {LEASE_SECONDS} s)")
    first = _spawn(root, work, "W1", ["--die-after", "lot-1"])
    second: subprocess.Popen[bytes] | None = None
    try:
        if not _kill_after_booking(first, work / "booked.marker"):
            out("error: W1 did not reach the booking of lot-1")
            return 1
        out("W1 booked lot-1 at the broker and was killed before the receipt.")
        second = _spawn(root, work, "W2", [])
        code = second.wait(timeout=WORKER_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        out("error: W2 did not finish in time")
        return 1
    finally:
        for process in (first, second):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=10)
    if code != 0:
        out(f"error: W2 stopped with exit code {code}")
        return 1
    return 0 if _report(work, run_id, out) else 1
