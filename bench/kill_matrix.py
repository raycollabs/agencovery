from __future__ import annotations

import argparse
import gc
import json
import multiprocessing
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from agencovery.model import END_STATES, EventKind, RecoveryPolicy, digest_of
from agencovery.model.digest import rfc3339
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock
from agencovery.testing.faults import FaultPoint
from agencovery.testing.remote import StoreHost
from bench.fake_broker import FakeBroker
from bench.kill_polaris import TENANT, booking_count, check_run, check_supersede
from bench.kill_worker import open_postgres, worker_main
from bench.report import COLUMNS, percentile, refuse_if_provider_key, write_csv

LEASE = 30
SUPERSEDE_SEED = 9001
ZOMBIES = {
    9002: ("AFTER_EFFECT_BEFORE_RECEIPT", 5, "idem", "zombie"),
    9003: ("BEFORE_INTENT", 5, "unsafe_noprobe", "zombie"),
}
STORES = ("memory", "sqlite")
PG_DSN = "AGENCOVERY_TEST_PG_DSN"
MODES = ("idem", "unsafe_probe", "unsafe_noprobe")
HITS = {
    FaultPoint.BEFORE_INTENT: 7,
    FaultPoint.AFTER_INTENT: 7,
    FaultPoint.AFTER_EFFECT_BEFORE_RECEIPT: 7,
    FaultPoint.AFTER_RECEIPT: 7,
    FaultPoint.DURING_SNAPSHOT_SAVE: 2,
    FaultPoint.AFTER_SNAPSHOT_BEFORE_CHECKPOINT: 2,
    FaultPoint.AFTER_CHECKPOINT: 2,
    FaultPoint.DURING_RESTORE: 1,
    FaultPoint.DURING_HEARTBEAT: 7,
}
BOOKING_POINTS = ("BEFORE_INTENT", "AFTER_INTENT", "AFTER_EFFECT_BEFORE_RECEIPT", "AFTER_RECEIPT")
POINTS: tuple[str, ...] = (*[p.value for p in HITS], "TIME")
WAIT = 120.0
GOOD_STATES = ("SUCCEEDED", "NEEDS_REVIEW")


@dataclass(frozen=True)
class Case:
    seed: int
    store: str
    point: str
    hit: int
    mode: str
    kind: str = "plain"


def plan_case(seed: int, store: str) -> Case:
    # Sample: Seed 4 gives point AFTER_RECEIPT in mode idem. Seed 4 gives this case each time.
    rng = random.Random(seed * 7919 + 13)  # noqa: S311
    point = POINTS[seed % len(POINTS)]
    mode = MODES[(seed // len(POINTS)) % len(MODES)]
    hits = HITS.get(FaultPoint(point), 1) if point != "TIME" else 1
    hit = rng.randrange(hits) if point != "TIME" else rng.randrange(1, 400)
    if point in BOOKING_POINTS and seed % 2 == 0:
        hit = rng.choice((2, 5))
    return Case(seed, store, point, hit, mode)


def stop_process(process: Any) -> None:
    # Sample: Stop with taskkill /F on Windows. Use SIGKILL elsewhere. The exit code is not 0.
    if sys.platform == "win32":
        command = ["taskkill", "/F", "/PID", str(process.pid)]
        subprocess.run(command, capture_output=True, check=False)  # noqa: S603
    else:
        os.kill(process.pid, signal.SIGKILL)


def wait_gone(process: Any, seconds: float = 30.0) -> bool:
    # Sample: The child closed its pipe but the exit is not read yet. Poll until it is gone.
    deadline = time.monotonic() + seconds
    while process.is_alive():
        if time.monotonic() >= deadline:
            return False
        process.join(0.05)
    return True


def kill_process(process: Any, stop: Callable[[Any], None] = stop_process) -> str | None:
    # Sample: The stop works. The child is gone and the exit code is not 0. Return None.
    # Sample: The stop is denied. The child lives after 30 s. Return "pid 4242 is still alive".
    try:
        stop(process)
    except OSError as error:
        if not wait_gone(process):
            return f"pid {process.pid} is still alive: {type(error).__name__}"
    if not wait_gone(process):
        return f"pid {process.pid} is still alive"
    if process.exitcode in (0, None):
        return f"pid {process.pid} has exit status {process.exitcode}"
    return None


def note(problem: str | None) -> str:
    # Sample: The kill gives "pid 4242 is still alive". Get ", kill not confirmed: pid 4242 ...".
    return f", kill not confirmed: {problem}" if problem else ""


def spawn(cfg: dict[str, Any]) -> Any:
    context = multiprocessing.get_context("spawn")
    process = context.Process(target=worker_main, args=(cfg,))
    process.start()
    return process


def stage_wait(process: Any, folder: Path, name: str) -> str:
    # Sample: W1 writes "W1.reached". Return "reached". If W1 exits first, return "exited".
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        if (folder / f"{name}.reached").exists():
            return "reached"
        if not process.is_alive():
            return "exited"
        time.sleep(0.002)
    return "timeout"


def make_schema(schema: str) -> None:
    # Sample: Create schema agc_k42_7 on the test server. The store migrates inside it.
    import psycopg

    with psycopg.connect(os.environ[PG_DSN], autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")


def drop_schema(schema: str) -> None:
    # Sample: Drop schema agc_k42_7 with all its rows. A second drop does nothing.
    import psycopg

    with psycopg.connect(os.environ[PG_DSN], autocommit=True) as admin:
        admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def wait_pg_unlocked(store: Any, schema: str, timeout: float = 5.0) -> bool:
    # Sample: Wait after a kill on schema agc_k42_7. Poll pg_locks until clear. Return True.
    query = (
        "SELECT 1 FROM pg_locks l "
        "JOIN pg_class c ON c.oid = l.relation "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND l.pid <> pg_backend_pid() LIMIT 1"
    )
    deadline = time.monotonic() + timeout
    while True:
        if store._run(lambda tx: tx.one(query, (schema,))) is None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)


def run_case(case: Case, root: Path, host: Any) -> dict[str, Any]:
    # Sample: Seed 4 on sqlite. Kill W1 after a receipt. W2 resumes. The row has the end state.
    # Sample: A TIME kill lands after W1 ended with exit 0. The row says killed false. No error.
    folder = root / f"{case.store}-{case.seed}"
    folder.mkdir(parents=True)
    clock = FileClock(folder / "clock.txt")
    broker_path = str(folder / "broker.db")
    FakeBroker(broker_path, keys_supported=case.mode == "idem")
    store: Any
    schema = f"agc_k{os.getpid()}_{case.seed}"
    if case.store == "sqlite":
        store = SqliteStore(str(folder / "agc.db"), clock=clock)
    elif case.store == "postgres":
        make_schema(schema)
        store = open_postgres(os.environ[PG_DSN], schema, clock)
    else:
        store = host.open(f"memory-{case.seed}", str(folder / "clock.txt"))
    revision = f"rev-{case.kind}-{case.seed}"
    run_id = store.create_run(
        tenant=TENANT,
        request_key=f"B-77-{case.seed}",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "deepseek-flash"},
        code_revision=revision,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="A-BOOKER",
        recovery_policy=RecoveryPolicy.ON,
        max_resumes=6,
    )
    stages = stages_for(case)
    base: dict[str, Any] = {
        "store": case.store,
        "store_path": str(folder / "agc.db"),
        "store_address": host.address if host else None,
        "store_authkey": host.authkey if host else None,
        "store_id": f"memory-{case.seed}",
        "pg_dsn": os.environ.get(PG_DSN),
        "pg_schema": schema,
        "clock_path": str(folder / "clock.txt"),
        "broker_path": broker_path,
        "blob_dir": str(folder / "blobs"),
        "folder": str(folder),
        "mode": case.mode,
        "revision": revision,
        "lease": LEASE,
        "seed": case.seed,
    }
    killed_at = 0.0
    resumed_at = 0.0
    errors: list[str] = []
    exits: list[int | None] = []
    waited = False
    workspace = final = folder / "ws-W1"
    if case.kind == "zombie":
        errors, killed_at, resumed_at = run_zombie(base, folder, clock, stages)
        stages = [] if errors else stages
    for index, stage in enumerate(stages if case.kind != "zombie" else []):
        name = f"W{index + 1}"
        workspace = folder / f"ws-{name}"
        cfg = {**base, "worker": name, "workspace": str(workspace), **stage}
        process = spawn(cfg)
        if stage["point"] == "TIME":
            wait_started(folder, name, process)
            time.sleep(stage["hit"] / 1000)
            outcome = "reached" if process.is_alive() else "exited"
        else:
            outcome = stage_wait(process, folder, name)
        if outcome == "reached" or (stage["point"] == "TIME" and process.is_alive()):
            problem = kill_process(process)
            missed = stage["point"] == "TIME" and process.exitcode == 0
            if not missed:
                exits.append(process.exitcode)
                if problem:
                    errors.append(f"{name}: kill not confirmed: {problem}")
                if case.store == "postgres":
                    wait_pg_unlocked(store, schema)
                killed_at = time.time()
                clock.advance(LEASE + 1)
                continue
        process.join(WAIT)
        if process.is_alive():
            errors.append(f"{name}: timeout{note(kill_process(process))}")
        if process.exitcode not in (0, None) and not (folder / f"{name}.done").exists():
            errors.append(f"{name}: exit {process.exitcode} {error_tail(folder, name)}")
        if (folder / f"{name}.resumed").exists() and killed_at:
            resumed_at = json.loads((folder / f"{name}.resumed").read_text())["at"]
        if killed_at and not waited and lease_is_live(folder, name, store, run_id, clock):
            # Sample: W2 is idle because W1 sent a late heartbeat. End the lease. Start W3 once.
            waited = True
            clock.advance(LEASE + 1)
            stages.append(stage)
            continue
        break
    for index in range(max(len(stages), len(stages_for(case)))):
        if (folder / f"W{index + 1}.resumed").exists():
            final = folder / f"ws-W{index + 1}"
    run = store.get_run(run_id, tenant=TENANT)
    failures = errors + check_run(
        store,
        run_id=run_id,
        broker_path=broker_path,
        blob_dir=str(folder / "blobs"),
        workspace=final,
        mode=case.mode,
        now=clock(),
    )
    if case.kind == "supersede":
        failures += check_supersede(store, run_id)
    if run.state not in END_STATES and run.wait_code is None:
        failures.append(f"no end state: {run.state.value}")
    deadline = last_deadline(run, store, run_id, folder)
    db_time = store_time(case, store, clock)
    row: dict[str, Any] = {
        "seed": case.seed,
        "store": case.store,
        "fault_point": case.point,
        "end_state": run.state.value,
        "broker_count": booking_count(broker_path),
        "resume_seconds": round(max(resumed_at - killed_at, 0.0), 6) if resumed_at else 0.0,
        "failures": failures,
        "mode": case.mode,
        "killed": killed_at > 0,
        "kind": case.kind,
        "extra_intents": extra_intents(store, run_id),
        "lease": LEASE,
        "generation": run.generation,
        "kill_exits": exits,
        "db_time": db_time,
        "deadline": deadline,
    }
    if case.store in ("sqlite", "postgres"):
        store.close()
    if case.store == "postgres":
        drop_schema(schema)
    return row


def run_zombie(
    base: dict[str, Any], folder: Path, clock: FileClock, stages: list[dict[str, Any]]
) -> tuple[list[str], float, float]:
    # Sample: W1 stops alive at lot-2. W2 finds the lease valid and idles. Clock +31 s. W2 finishes.
    errors: list[str] = []
    first = spawn({**base, "worker": "W1", "workspace": str(folder / "ws-W1"), **stages[0]})
    if stage_wait(first, folder, "W1") != "reached":
        problem = kill_process(first)
        return [f"W1: fault not reached{note(problem)}"], 0.0, 0.0
    early = spawn({**base, "worker": "W2", "workspace": str(folder / "ws-W2"), **stages[1]})
    early.join(WAIT)
    if early.exitcode != 0:
        errors.append(f"W2: worker error, exit {early.exitcode} {error_tail(folder, 'W2')}")
    elif json.loads((folder / "W2.done").read_text())["result"] != "idle":
        errors.append("W2: claimed a run with a valid lease")
    (folder / "W2.done").unlink(missing_ok=True)
    clock.advance(LEASE + 1)
    started = time.time()
    second = spawn({**base, "worker": "W2", "workspace": str(folder / "ws-W2"), **stages[1]})
    second.join(WAIT)
    if second.exitcode != 0:
        errors.append(f"W2: exit {second.exitcode} {error_tail(folder, 'W2')}")
    resumed = (
        json.loads((folder / "W2.resumed").read_text())["at"]
        if (folder / "W2.resumed").exists()
        else 0.0
    )
    (folder / "W1.reached.release").write_text("go", encoding="ascii")
    first.join(WAIT)
    if first.is_alive():
        errors.append(f"W1: did not stop after release{note(kill_process(first))}")
    trace = (folder / "W1.error").read_text() if (folder / "W1.error").exists() else ""
    if first.exitcode == 0 or "STALE_GENERATION" not in trace:
        errors.append("W1: the stale worker was not fenced")
    return errors, started, resumed


def extra_intents(store: Any, run_id: str) -> int:
    # Sample: A run with 7 effects and one rerun has 8 intents. Get 1 extra intent.
    events = store.read_events(run_id, tenant=TENANT)
    return max(sum(1 for e in events if e.kind == EventKind.EFFECT_INTENT) - 7, 0)


def store_time(case: Case, store: Any, clock: FileClock) -> str:
    # Sample: Read PostgreSQL store time with shift. Get an RFC 3339 timestamp ending in Z.
    if case.store == "postgres":
        return str(store._run(lambda tx: rfc3339(tx.now())))
    return rfc3339(clock())


def last_deadline(run: Any, store: Any, run_id: str, folder: Path) -> str | None:
    # Sample: Read the deadline from run, W*.resumed, or a LEASE_EXPIRED event.
    if run.lease_until is not None:
        return str(run.lease_until)
    deadlines = [
        json.loads(path.read_text()).get("deadline") for path in sorted(folder.glob("W*.resumed"))
    ]
    found = [str(item) for item in deadlines if item]
    if found:
        return found[-1]
    events = store.read_events(run_id, tenant=TENANT)
    expired = [
        str(e.body["lease_until"])
        for e in events
        if e.kind == EventKind.LEASE_EXPIRED and "lease_until" in e.body
    ]
    return expired[-1] if expired else None


def lease_is_live(folder: Path, name: str, store: Any, run_id: str, clock: FileClock) -> bool:
    # Sample: W2 is idle at 10:00:31. The lease of W1 ends at 10:01:01. Get True.
    # Sample: W2 is idle at 10:00:31. The lease of W1 ended at 10:00:30. Get False.
    path = folder / f"{name}.done"
    if not path.exists() or json.loads(path.read_text())["result"] != "idle":
        return False
    run = store.get_run(run_id, tenant=TENANT)
    if run.state.value != "RUNNING" or run.lease_until is None:
        return False
    return bool(datetime.fromisoformat(run.lease_until) > clock())


def wait_started(folder: Path, name: str, process: Any) -> None:
    # Sample: W1 writes "W1.resumed" after the claim. The parent starts the kill timer then.
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline and process.is_alive():
        if (folder / f"{name}.resumed").exists():
            return
        time.sleep(0.002)


def stages_for(case: Case) -> list[dict[str, Any]]:
    # Sample: Point DURING_RESTORE kills W1 after a checkpoint and W2 in the restore. W3 finishes.
    rule = {"rule_text": "Cash trades settle T+1.", "pace_ms": 0}
    if case.kind == "supersede":
        changed = {**rule, "rule_text": "Cash trades settle T+2."}
        first = {**rule, "point": FaultPoint.AFTER_RECEIPT.value, "hit": 1}
        second = {**changed, "point": FaultPoint.AFTER_RECEIPT.value, "hit": 0}
        return [first, second, {**changed, "point": None, "hit": 0}]
    if case.point == "DURING_RESTORE":
        first = {"point": FaultPoint.AFTER_CHECKPOINT.value, "hit": case.seed % 2}
        second = {"point": FaultPoint.DURING_RESTORE.value, "hit": 0}
        return [{**rule, **first}, {**rule, **second}, {**rule, "point": None, "hit": 0}]
    if case.kind == "zombie":
        stop = {**rule, "point": case.point, "hit": case.hit}
        return [stop, {**rule, "point": None, "hit": 0}]
    paced = {**rule, "pace_ms": 3 if case.point == "TIME" else 0}
    first = {"point": case.point, "hit": case.hit}
    return [{**paced, **first}, {**rule, "point": None, "hit": 0}]


def error_tail(folder: Path, name: str) -> str:
    # Sample: W2 wrote a trace that ends with "OperationalError: too many clients". Get that line.
    path = folder / f"{name}.error"
    if not path.exists():
        return ""
    lines = [line for line in json.loads(path.read_text())["trace"].splitlines() if line.strip()]
    return lines[-1][:160] if lines else ""


def run_matrix(
    seeds: int, stores: tuple[str, ...], out: Path, commit: str, jobs: int = 4, first_seed: int = 0
) -> dict[str, Any]:
    # Sample: Run 50 seeds on memory and sqlite. Write the CSV and the JSON. Get failures [].
    # Sample: Give first_seed 2000 and seeds 3. The cases use seeds 2000, 2001 and 2002.
    refuse_if_provider_key(os.environ)
    out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="agc-kill-", dir=out))
    rows: list[dict[str, Any]] = []
    try:
        for store in stores:
            cases = [plan_case(seed, store) for seed in range(first_seed, first_seed + seeds)]
            cases.append(Case(SUPERSEDE_SEED, store, "SUPERSEDE", 0, "idem", "supersede"))
            cases += [Case(seed, store, *spec) for seed, spec in ZOMBIES.items()]
            if store == "memory":
                with StoreHost() as host:
                    rows += run_all(cases, root, host, jobs)
            else:
                rows += run_all(cases, root, None, jobs)
    finally:
        gc.collect()
        shutil.rmtree(root, ignore_errors=True)
    write_csv(out / "kill_matrix.csv", rows)
    failures = [
        {"seed": r["seed"], "store": r["store"], "why": r["failures"]}
        for r in rows
        if r["failures"]
    ]
    times = [float(r["resume_seconds"]) for r in rows if float(r["resume_seconds"]) > 0]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["end_state"]] = counts.get(row["end_state"], 0) + 1
    kills: dict[str, dict[str, int]] = {name: {} for name in stores}
    for row in rows:
        if row["killed"] and row["kind"] == "plain":
            by_point = kills[row["store"]]
            by_point[row["fault_point"]] = by_point.get(row["fault_point"], 0) + 1
    summary = {
        "commit": commit,
        "seeds": seeds,
        "stores": list(stores),
        "runs": len(rows),
        "killed": sum(1 for r in rows if r["killed"]),
        "kills_by_point": kills,
        "recovery_rate": recovery_rate(rows),
        "duplicate_bookings": sum(
            1 for r in rows for why in r["failures"] if why.startswith(("polaris2", "polaris3"))
        ),
        "extra_intents_per_kill": extra_per_kill(rows),
        "counts": counts,
        "failures": failures,
        "resume_p50": percentile(times, 50) if times else 0.0,
        "resume_p95": percentile(times, 95) if times else 0.0,
        "columns": list(COLUMNS),
        "lease": LEASE,
        "kills_confirmed": sum(len(r["kill_exits"]) for r in rows),
    }
    (out / "kill_matrix.json").write_text(json.dumps(summary, sort_keys=True), encoding="utf-8")
    return summary


def recovery_rate(rows: list[dict[str, Any]]) -> float:
    # Sample: 100 killed runs. 100 end SUCCEEDED or NEEDS_REVIEW with no failure. Get 1.0.
    killed = [r for r in rows if r["killed"]]
    good = [r for r in killed if not r["failures"] and r["end_state"] in GOOD_STATES]
    return round(len(good) / len(killed), 6) if killed else 0.0


def extra_per_kill(rows: list[dict[str, Any]]) -> float:
    # Sample: 97 killed runs with 40 extra intents in all. Get 0.412371.
    killed = [r for r in rows if r["killed"]]
    return round(sum(r["extra_intents"] for r in killed) / len(killed), 6) if killed else 0.0


def run_all(cases: list[Case], root: Path, host: Any, jobs: int) -> list[dict[str, Any]]:
    # Sample: Run 4 seeds at the same time. Each seed has its own folder and run ID.
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(lambda case: run_case(case, root, host), cases))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--quick", action="store_true")
    group.add_argument("--full", action="store_true")
    parser.add_argument("--out", default="bench/results")
    parser.add_argument("--stores", default=",".join(STORES))
    parser.add_argument("--commit", default="unknown")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--seeds", type=int, default=0)
    parser.add_argument("--first-seed", type=int, default=0)
    args = parser.parse_args(argv)
    seeds = args.seeds or (50 if args.quick else 1000)
    summary = run_matrix(
        seeds,
        tuple(args.stores.split(",")),
        Path(args.out),
        args.commit,
        args.jobs,
        args.first_seed,
    )
    print(json.dumps({k: summary[k] for k in ("runs", "counts", "failures")}))
    return 1 if summary["failures"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
