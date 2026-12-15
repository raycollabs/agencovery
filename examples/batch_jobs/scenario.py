import argparse
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from bench.fake_broker import FakeBroker

from agencovery.engine.status import RunStatus, describe_run
from agencovery.model import digest_of
from agencovery.store.sqlite import SqliteStore
from examples.batch_jobs.agent import STEPS, TENANT, revision_of

JOBS = 10
KILL_PERCENT = {2: 20, 4: 30, 6: 50, 8: 80, 10: 90}
LEASE_SECONDS = 10
STEP_PAUSE = 0.3
WAIT_SECONDS = 90.0
Out = Callable[[str], None]


def repo_root() -> Path:
    # Sample: This file sits in examples/batch_jobs. Get the checkout folder two levels up.
    return Path(__file__).resolve().parents[2]


def worker_command(root: Path, job: int, worker: str, extra: list[str]) -> list[str]:
    # Sample: Job 4, worker R1. Get the argument list that starts the job worker for job 4.
    return [
        sys.executable,
        "-m",
        "examples.batch_jobs.worker",
        "--root",
        str(root),
        "--worker",
        worker,
        "--job",
        str(job),
        "--lease",
        str(LEASE_SECONDS),
        "--pause",
        str(STEP_PAUSE),
        *extra,
    ]


def recover_command_for(root: Path) -> Callable[[RunStatus], list[str]]:
    # Sample: A crashed run with revision rev-job-04 gives a worker command for job 4.
    def build(status: RunStatus) -> list[str]:
        job = int(status.code_revision.rsplit("-", 1)[1])
        return worker_command(root, job, f"R{status.generation + 1}-{job:02d}", [])

    return build


def _spawn(root: Path, command: list[str]) -> subprocess.Popen[bytes]:
    # Sample: Start one worker process. Its log goes to a file in the work folder.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(repo_root()), str(repo_root() / "src")])
    name = f"{command[command.index('--worker') + 1]}.log"
    with (root / name).open("ab") as log:
        return subprocess.Popen(command, cwd=repo_root(), env=env, stdout=log, stderr=log)  # noqa: S603


def create_runs(root: Path, jobs: int = JOBS) -> list[str]:
    # Sample: Make 10 runs. Job 3 has request key "job-03" and revision "rev-job-03".
    store = SqliteStore(str(root / "agc.db"))
    try:
        return [
            store.create_run(
                tenant=TENANT,
                request_key=f"job-{n:02d}",
                spec_digest=digest_of("S-BATCH-JOB"),
                pins={"model": "none"},
                code_revision=revision_of(n),
                max_micro_usd=100_000,
                requester="U-ANA",
                principal="agent-batch",
            )
            for n in range(1, jobs + 1)
        ]
    finally:
        store.close()


def statuses(root: Path) -> list[RunStatus]:
    # Sample: Read 10 runs from the store. Get 10 statuses in job order.
    store = SqliteStore(str(root / "agc.db"))
    try:
        now = datetime.now(UTC)
        pairs = store.list_run_ids(TENANT)  # type: ignore[attr-defined]
        found = [describe_run(store, tenant, run_id, now) for tenant, run_id in pairs]
    finally:
        store.close()
    return sorted(found, key=lambda s: s.code_revision)


def print_table(root: Path, title: str, out: Out) -> list[RunStatus]:
    # Sample: Print one line per run: job, health, state, percent, resumes and open effects.
    found = statuses(root)
    out(title)
    out("  job  health       state       progress  gen  resumes  last event")
    for item in found:
        percent = "unknown" if item.progress is None else f"{item.progress.percent}%"
        out(
            f"  {item.code_revision[-2:]}   {item.health:<12} {item.state:<11} {percent:<9} "
            f"{item.generation:<4} {item.resumes:<8} {item.last_kind}"
        )
    return found


def _wait_markers(
    root: Path, jobs: list[int], processes: dict[int, subprocess.Popen[bytes]]
) -> None:
    # Sample: Wait for the marker of jobs 2, 4, 6, 8, 10. Kill each worker when its marker shows.
    pending = set(jobs)
    deadline = time.monotonic() + WAIT_SECONDS
    while pending and time.monotonic() < deadline:
        for job in sorted(pending):
            if (root / f"job{job:02d}.marker").exists():
                processes[job].kill()
                processes[job].wait(timeout=10)
                pending.discard(job)
            elif processes[job].poll() is not None:
                code = processes[job].returncode
                raise RuntimeError(f"worker of job {job} exited early with code {code}")
        time.sleep(0.05)
    if pending:
        raise TimeoutError(f"no marker for jobs {sorted(pending)}")


def start_and_kill(root: Path, out: Out, jobs: int = JOBS) -> None:
    # Sample: Start 10 workers. Kill jobs 2, 4, 6, 8, 10 at 20, 30, 50, 80, 90 percent.
    create_runs(root, jobs)
    processes: dict[int, subprocess.Popen[bytes]] = {}
    for job in range(1, jobs + 1):
        extra = []
        if job in KILL_PERCENT:
            extra = ["--die-at", str(STEPS * KILL_PERCENT[job] // 100)]
        processes[job] = _spawn(root, worker_command(root, job, f"W{job:02d}", extra))
    out(f"Started {jobs} workers. They book {STEPS} steps each.")
    _wait_markers(root, [job for job in KILL_PERCENT if job <= jobs], processes)
    for job, process in processes.items():
        if job not in KILL_PERCENT and process.wait(timeout=WAIT_SECONDS) != 0:
            raise RuntimeError(f"worker of job {job} failed")
    out(f"Killed {len(KILL_PERCENT)} workers at {sorted(KILL_PERCENT.values())} percent.")
    time.sleep(LEASE_SECONDS + 1)
    out(f"Waited {LEASE_SECONDS + 1} s. The leases of the killed workers have ended.")


def recover_all(root: Path, out: Out) -> None:
    # Sample: Start a new worker for each crashed run. Each one waits for the old lease to end.
    crashed = [s for s in statuses(root) if s.health == "CRASHED"]
    build = recover_command_for(root)
    started = [_spawn(root, build(s)) for s in crashed]
    out(f"Started {len(started)} recovery workers.")
    for process in started:
        if process.wait(timeout=WAIT_SECONDS) != 0:
            raise RuntimeError("a recovery worker failed")


def check_ledger(root: Path, jobs: int = JOBS) -> tuple[int, int]:
    # Sample: 10 jobs of 10 steps give 100 rows and 100 lots. A duplicate gives less.
    ledger = FakeBroker(root / "broker.db", keys_supported=True)
    rows = ledger.row_count()
    return rows, jobs * STEPS


def dashboard_hint(root: Path) -> str:
    # Sample: Give the work folder. Get the one-line dashboard command with the worker template.
    template = (
        f"{Path(sys.executable).as_posix()} -m examples.batch_jobs.worker --root {root.as_posix()} "
        f"--worker {{worker}} --revision {{revision}} --lease {LEASE_SECONDS} --pause {STEP_PAUSE}"
    )
    return (
        f'python -m agencovery.cli dashboard --store "sqlite:///{root.as_posix()}/agc.db" '
        f'--tenant {TENANT} --worker-cmd "{template}"'
    )


def run_scenario(base: Path | None, out: Out, hold: bool = False, jobs: int = JOBS) -> int:
    # Sample: Run 10 jobs and 5 kills. Recover. End with 100 bookings and exit code 0.
    root = Path(tempfile.mkdtemp(prefix="agencovery-jobs-", dir=base))
    out(f"Work folder: {root}")
    start_and_kill(root, out, jobs)
    print_table(root, "After the kills", out)
    if hold:
        out(f"Hold mode. Start the dashboard with: {dashboard_hint(root)}")
        return 0
    recover_all(root, out)
    final = print_table(root, "After the recovery", out)
    rows, expected = check_ledger(root, jobs)
    out(f"Ledger rows: {rows}. Expected: {expected}.")
    good = rows == expected and all(s.state == "SUCCEEDED" for s in final)
    out("Result: " + ("all jobs finished, 0 duplicate bookings" if good else "FAILED"))
    return 0 if good else 1


def main(argv: list[str]) -> int:
    # Sample: Run "scenario --hold". 5 runs stay crashed. The dashboard recovers them.
    top = argparse.ArgumentParser()
    top.add_argument("--hold", action="store_true")
    top.add_argument("--base", type=Path)
    args = top.parse_args(argv)
    return run_scenario(args.base, print, args.hold)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
