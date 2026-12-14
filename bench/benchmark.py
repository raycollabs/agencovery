from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from bench.kill_matrix import LEASE, run_matrix
from bench.overhead import git_commit, run_overhead, store_kinds


def run_benchmark(out: Path, seeds: int, effects: int, commit: str) -> dict[str, Any]:
    # Sample: Run 50 kill seeds and 200 effects. Write benchmark.json with the commit hash.
    # Sample: Set the PostgreSQL test DSN. The matrix and the overhead run on three stores.
    overhead = run_overhead(out, effects, commit)
    stores = store_kinds()
    matrix = run_matrix(seeds, stores, out, commit)
    body = {
        "commit": commit,
        "environment": overhead["environment"],
        "inputs": {
            "seeds": seeds,
            "effects": effects,
            "lease_seconds": LEASE,
            "stores": list(stores),
        },
        "recovery_rate": matrix["recovery_rate"],
        "duplicate_bookings": matrix["duplicate_bookings"],
        "resume_seconds": {"p50": matrix["resume_p50"], "p95": matrix["resume_p95"]},
        "extra_intents_per_kill": matrix["extra_intents_per_kill"],
        "polaris_failures": len(matrix["failures"]),
        "overhead": overhead["stores"],
    }
    (out / "benchmark.json").write_text(
        json.dumps(body, sort_keys=True, indent=1), encoding="utf-8"
    )
    return body


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="bench/results")
    parser.add_argument("--seeds", type=int, default=50)
    parser.add_argument("--effects", type=int, default=200)
    parser.add_argument("--commit", default="")
    args = parser.parse_args(argv)
    body = run_benchmark(Path(args.out), args.seeds, args.effects, args.commit or git_commit())
    print(
        json.dumps(
            {k: body[k] for k in ("recovery_rate", "duplicate_bookings", "polaris_failures")}
        )
    )
    return 1 if body["polaris_failures"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
