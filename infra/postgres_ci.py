from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = os.environ.get("PGHOST", "127.0.0.1")
PORT = int(os.environ.get("PGPORT", "5432"))
WAIT_SECONDS = int(os.environ.get("PGWAIT", "60"))


def accepts_connection() -> bool:
    # Sample: Open 127.0.0.1 port 5432. A live server returns True.
    try:
        with socket.create_connection((HOST, PORT), timeout=2):
            return True
    except OSError:
        return False


def wait_until_ready() -> bool:
    # Sample: Poll port 5432 for 60 seconds. Stop when the socket opens.
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if accepts_connection():
            print(f"postgres ready: {HOST}:{PORT}")
            return True
        time.sleep(1)
    print(f"postgres not ready: {HOST}:{PORT}")
    return False


def marker_present() -> bool:
    # Sample: A test file contains pytest.mark.postgres. Return True.
    for folder in (ROOT / "tests", ROOT / "src"):
        if not folder.is_dir():
            continue
        for path in folder.rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if "pytest.mark.postgres" in text:
                return True
    return False


def main() -> int:
    # Sample: No test has the postgres marker. Print the skip line. Exit 0.
    if not wait_until_ready():
        return 1
    if not marker_present():
        print("postgres job skip: no test uses the postgres marker")
        return 0
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-m", "postgres"],
        cwd=ROOT,
        shell=False,
        check=False,
    )
    if completed.returncode == 5:
        print("postgres job skip: pytest collected no postgres tests")
        return 0
    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())
