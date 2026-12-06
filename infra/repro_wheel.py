from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    # Sample: Hash the bytes of one wheel. Return 64 hex characters.
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_wheel(folder_name: str) -> Path:
    # Sample: Build one wheel into infra/_wheel_out. Return the wheel path.
    env = os.environ.copy()
    env["SOURCE_DATE_EPOCH"] = "315532800"
    env["PYTHONHASHSEED"] = "0"
    folder = ROOT / "infra" / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            ".",
            "--no-deps",
            "--no-build-isolation",
            "-w",
            f"infra/{folder_name}",
        ],
        cwd=ROOT,
        shell=False,
        check=False,
        env=env,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"wheel build exit {completed.returncode}")
    wheels = sorted(folder.glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"wheel count {len(wheels)}")
    return wheels[0]


def main() -> int:
    # Sample: Build the wheel twice. Print two equal SHA-256 digests. Exit 0.
    try:
        first = digest(build_wheel("_wheel_a"))
        second = digest(build_wheel("_wheel_b"))
    finally:
        shutil.rmtree(ROOT / "infra" / "_wheel_a", ignore_errors=True)
        shutil.rmtree(ROOT / "infra" / "_wheel_b", ignore_errors=True)
    print(f"wheel_digest_a={first}")
    print(f"wheel_digest_b={second}")
    if first != second:
        print("reproducible build failed: digests differ")
        return 1
    print("reproducible build passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
