import subprocess
import sys
import tempfile
from pathlib import Path

WANTED = "Broker ledger: 2 bookings"


def demo_is_good(code: int, text: str) -> bool:
    # Sample: Exit 0 with "Broker ledger: 2 bookings" gives True. 3 bookings gives False.
    return code == 0 and WANTED in text


def main() -> int:
    # Sample: Install the newest release from PyPI in a new environment. Run the demo there.
    # Sample: The demo shows 2 bookings. Exit 0.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        base = Path(folder)
        env = base / "env"
        subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)  # noqa: S603
        python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        install = [str(python), "-m", "pip", "install", "--no-cache-dir", "agencovery"]
        subprocess.run(install, check=True, cwd=base)  # noqa: S603
        demo = [str(python), "-m", "agencovery.cli", "demo", "--dir", str(base / "work")]
        done = subprocess.run(  # noqa: S603
            demo, cwd=base, capture_output=True, text=True, timeout=300, check=False
        )
    print(done.stdout + done.stderr)
    return 0 if demo_is_good(done.returncode, done.stdout) else 1


if __name__ == "__main__":
    sys.exit(main())
