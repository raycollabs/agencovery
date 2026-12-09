from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BATCH_SECONDS_GUESS = 420.0


def batch_command(out: Path, stores: str, seeds: int, first_seed: int, commit: str) -> list[str]:
    # Sample: Batch 2 of night 100 uses first seed 100200. The command has --first-seed 100200.
    return [
        sys.executable,
        "bench/kill_matrix.py",
        "--full",
        "--seeds",
        str(seeds),
        "--first-seed",
        str(first_seed),
        "--stores",
        stores,
        "--out",
        str(out),
        "--commit",
        commit,
        "--jobs",
        "4",
    ]


def run_window(
    out_root: Path, minutes: int, stores: str, seeds: int, commit: str, today: dt.date
) -> dict[str, object]:
    # Sample: Give 60 minutes. Run batches of 100 seeds until 53 minutes pass. Stop at 60 minutes.
    start = time.monotonic()
    deadline = start + minutes * 60
    night = out_root / today.isoformat()
    night.mkdir(parents=True, exist_ok=True)
    runs = 0
    failures: list[object] = []
    batch = 0
    longest = BATCH_SECONDS_GUESS
    while time.monotonic() + longest < deadline:
        first_seed = (today.toordinal() % 1000) * 100000 + batch * seeds
        began = time.monotonic()
        try:
            done = subprocess.run(  # noqa: S603
                batch_command(night / f"batch-{batch:02d}", stores, seeds, first_seed, commit),
                timeout=max(60.0, deadline - began),
                capture_output=True,
                text=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            failures.append({"batch": batch, "why": "window ended inside the batch"})
            break
        longest = max(longest, time.monotonic() - began)
        if done.returncode != 0:
            failures.append({"batch": batch, "why": done.stdout[-400:] + done.stderr[-400:]})
        try:
            runs += int(json.loads(done.stdout.strip().splitlines()[-1])["runs"])
        except (ValueError, KeyError, IndexError):
            failures.append({"batch": batch, "why": "no summary line"})
        batch += 1
    summary: dict[str, object] = {
        "date": today.isoformat(),
        "stores": stores,
        "batches": batch,
        "runs": runs,
        "failures": failures,
        "seconds": round(time.monotonic() - start),
    }
    (night / "nightly_summary.json").write_text(json.dumps(summary, sort_keys=True), "utf-8")
    return summary


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="bench/results/nightly")
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--stores", default="memory,sqlite")
    parser.add_argument("--seeds", type=int, default=100)
    parser.add_argument("--commit", default="unknown")
    args = parser.parse_args(argv)
    if "postgres" in args.stores and not os.environ.get("AGENCOVERY_TEST_PG_DSN"):
        print("postgres needs AGENCOVERY_TEST_PG_DSN")
        return 2
    summary = run_window(
        Path(args.out), args.minutes, args.stores, args.seeds, args.commit, dt.date.today()
    )
    print(json.dumps(summary, sort_keys=True))
    return 1 if summary["failures"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
