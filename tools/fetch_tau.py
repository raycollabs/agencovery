import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "https://raw.githubusercontent.com/sierra-research/tau-bench"


def main(argv: list[str]) -> int:
    # Sample: Fetch 4 files into ../tau-data. Check each SHA-256. A second run downloads nothing.
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    from bench.tau_replay import COMMIT, FILES

    top = argparse.ArgumentParser()
    top.add_argument("--out", type=Path, required=True)
    folder: Path = top.parse_args(argv).out
    folder.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        path = folder / name
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
            print(f"ready {name}")
            continue
        url = f"{HOST}/{COMMIT}/historical_trajectories/{name}"
        with urllib.request.urlopen(url, timeout=120) as answer:  # noqa: S310
            data = answer.read()
        if hashlib.sha256(data).hexdigest() != digest:
            print(f"wrong digest: {name}")
            return 1
        path.write_bytes(data)
        print(f"fetched {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
