from __future__ import annotations

import subprocess
import sys
import time


def main() -> int:
    # Sample: Start a child that sleeps. Kill it. The exit code is not 0.
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        shell=False,
    )
    time.sleep(0.3)
    child.kill()
    code = child.wait(timeout=15)
    print(f"child_exit={code}")
    if code in (0, None):
        print("kill test failed: child exit is 0")
        return 1
    print("kill test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
