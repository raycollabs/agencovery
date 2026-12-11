import argparse
import sys
import time
from pathlib import Path

from bench.fake_broker import FakeBroker

from agencovery.adapters import open_session
from agencovery.store.sqlite import SqliteStore
from examples.batch_jobs.agent import STEPS, TENANT, revision_of, run_job

CLAIM_WAIT_SECONDS = 60.0
KILL_WAIT_SECONDS = 120.0


def main(argv: list[str]) -> int:
    # Sample: Start worker W1 for job 5 with --die-at 5. It books 5 steps, writes a marker, waits.
    top = argparse.ArgumentParser()
    top.add_argument("--root", type=Path, required=True)
    top.add_argument("--worker", required=True)
    top.add_argument("--job", type=int, default=0)
    top.add_argument("--revision")
    top.add_argument("--lease", type=int, default=3)
    top.add_argument("--steps", type=int, default=STEPS)
    top.add_argument("--die-at", type=int, default=0)
    top.add_argument("--pause", type=float, default=0.0)
    args = top.parse_args(argv)
    root: Path = args.root
    store = SqliteStore(str(root / "agc.db"))
    broker = FakeBroker(root / "broker.db", keys_supported=True)

    def after_step(number: int) -> None:
        time.sleep(args.pause)
        if number == args.die_at:
            (root / f"job{args.job:02d}.marker").write_text(str(number), encoding="utf-8")
            time.sleep(KILL_WAIT_SECONDS)

    deadline = time.monotonic() + CLAIM_WAIT_SECONDS
    while time.monotonic() < deadline:
        session = open_session(
            store,
            tenant=TENANT,
            worker=args.worker,
            code_revisions=[args.revision or revision_of(args.job)],
            lease_seconds=args.lease,
        )
        if session is not None:
            with session:
                run_job(session, broker, args.job, args.steps, after_step)
            store.close()
            return 0
        time.sleep(0.3)
    store.close()
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
