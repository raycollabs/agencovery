import argparse
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from bench.fake_broker import FakeBroker

from agencovery.store.sqlite import SqliteStore
from examples.trade_flows.db import connect, reset, seed

KILLS = {
    "kafka": ["K-005:after-book", "K-012:before-ack"],
    "outbox": ["O-008:after-book", "O-015:before-ack"],
}
WAIT_SECONDS = 120.0
Out = Callable[[str], None]


def repo_root() -> Path:
    # Sample: This file sits in examples/trade_flows. Get the checkout folder two levels up.
    return Path(__file__).resolve().parents[2]


def spawn(
    root: Path, dsn: str, schema: str, flow: str, worker: str, die: str | None, naive: bool
) -> subprocess.Popen[bytes]:
    # Sample: Start worker W-K1 for the kafka flow with a kill spec. Its log is in the work folder.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(repo_root()), str(repo_root() / "src")])
    command = [
        sys.executable,
        "-m",
        "examples.trade_flows.worker",
        "--root",
        str(root),
        "--dsn",
        dsn,
        "--schema",
        schema,
        "--flow",
        flow,
        "--worker",
        worker,
    ]
    if die:
        command += ["--die", die]
    if naive:
        command.append("--naive")
    with (root / f"{worker}.log").open("ab") as log:
        return subprocess.Popen(command, cwd=repo_root(), env=env, stdout=log, stderr=log)  # noqa: S603


def run_flow(root: Path, dsn: str, schema: str, flow: str, naive: bool) -> int:
    # Sample: Flow kafka has 2 kill specs. Start 3 workers in turn. 2 die. The third finishes.
    kills = 0
    for number, die in enumerate([*KILLS[flow], None], start=1):
        worker = f"W-{flow[0].upper()}{number}"
        process = spawn(root, dsn, schema, flow, worker, die, naive)
        if die is None:
            if process.wait(timeout=WAIT_SECONDS) != 0:
                raise RuntimeError(f"{worker} failed")
            return kills
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and process.poll() is None:
            marker = root / f"kill-{die.split(':')[0]}.marker"
            if marker.exists() and marker.read_text() == die:
                process.kill()
                process.wait(timeout=10)
                kills += 1
                marker.unlink()
                break
            time.sleep(0.05)
        else:
            if process.poll() not in (None,):
                raise RuntimeError(f"{worker} stopped early with code {process.returncode}")
    return kills


def count_rows(path: Path, naive: bool) -> tuple[int, int]:
    # Sample: 40 trades booked once each give (40, 40). One duplicate gives (41, 40).
    import sqlite3

    con = sqlite3.connect(str(path))
    try:
        rows = con.execute("SELECT COUNT(*), COUNT(DISTINCT lot) FROM booking").fetchone()
    finally:
        con.close()
    return int(rows[0]), int(rows[1])


def run_scenario(
    base: Path | None,
    dsn: str,
    out: Out,
    naive: bool = False,
    trades: int = 20,
    flows: tuple[str, ...] = ("kafka", "outbox"),
) -> int:
    # Sample: 20 Kafka and 20 outbox trades, 4 kills. Agencovery gives 40 rows. Naive gives more.
    root = Path(tempfile.mkdtemp(prefix="agencovery-flows-", dir=base))
    schema = "tf_" + root.name.split("-")[-1].lower()
    reset(dsn, schema)
    seed(dsn, schema, trades if "kafka" in flows else 0, trades if "outbox" in flows else 0)
    SqliteStore(str(root / "agc.db")).close()
    FakeBroker(root / ("naive.db" if naive else "broker.db"), keys_supported=not naive)
    mode = "NAIVE (no Agencovery)" if naive else "WITH Agencovery"
    out(f"Mode: {mode}. Work folder: {root}")
    results: dict[str, int] = {}
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {flow: pool.submit(run_flow, root, dsn, schema, flow, naive) for flow in flows}
        results = {flow: future.result() for flow, future in futures.items()}
    out(f"Kills: {results}")
    path = root / ("naive.db" if naive else "broker.db")
    rows, distinct = count_rows(path, naive)
    with connect(dsn, schema) as con:
        booked = con.execute("SELECT COUNT(*) FROM trade WHERE status = 'BOOKED'").fetchone()
        offset = con.execute("SELECT next_offset FROM consumer_offset").fetchone()
        published = con.execute(
            "SELECT COUNT(*) FROM trade_outbox WHERE state = 'PUBLISHED'"
        ).fetchone()
    out(f"Trades: {len(flows) * trades}. Broker rows: {rows}. Distinct trades booked: {distinct}.")
    out(f"Trades with status BOOKED: {booked[0] if booked else '?'}")
    if "kafka" in flows:
        out(f"Kafka offset: {offset[0] if offset else '?'} of {trades}.")
    if "outbox" in flows:
        out(f"Outbox PUBLISHED: {published[0] if published else '?'} of {trades}.")
    out(f"Duplicate bookings: {rows - distinct}")
    out(f"Agencovery store: sqlite:///{(root / 'agc.db').as_posix()}  tenant T-TRADING")
    good = rows == distinct == len(flows) * trades
    out("Result: " + ("each trade booked once" if good else "DUPLICATES or MISSING"))
    return 0 if good else 1


def main(argv: list[str]) -> int:
    # Sample: Run "scenario --dsn ... --naive". Expect duplicates and exit code 1.
    top = argparse.ArgumentParser()
    top.add_argument("--dsn", default=os.environ.get("AGENCOVERY_TEST_PG_DSN", ""))
    top.add_argument("--base", type=Path)
    top.add_argument("--naive", action="store_true")
    top.add_argument("--flows", default="kafka,outbox")
    args = top.parse_args(argv)
    if not args.dsn:
        print("error: give --dsn or set AGENCOVERY_TEST_PG_DSN")
        return 2
    return run_scenario(args.base, args.dsn, print, args.naive, flows=tuple(args.flows.split(",")))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
