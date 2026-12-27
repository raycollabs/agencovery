import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRST = 10_000
SEEDS = 400


def seeds_for(run_number: int) -> range:
    # Sample: Run 1 uses seeds 10000 to 10399. Run 2 uses seeds 10400 to 10799.
    start = FIRST + (run_number - 1) * SEEDS
    return range(start, start + SEEDS)


def main(argv: list[str]) -> int:
    # Sample: Run 7 on sqlite. Kill 400 new seeds. Print the failed seeds. Exit 1 for a failure.
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    from bench.kill_matrix import run_matrix

    top = argparse.ArgumentParser()
    top.add_argument("--store", choices=["memory", "sqlite"], required=True)
    top.add_argument("--run-number", type=int, required=True)
    args = top.parse_args(argv)
    seeds = seeds_for(args.run_number)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        found = run_matrix(
            len(seeds), (args.store,), Path(folder), commit="watch", first_seed=seeds.start
        )
    print(json.dumps({"first_seed": seeds.start, "runs": found["runs"], "counts": found["counts"]}))
    for row in found["failures"]:
        print(json.dumps(row))
    return 1 if found["failures"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
