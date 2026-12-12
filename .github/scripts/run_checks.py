import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts"
PY = sys.executable

CHECKS: list[tuple[str, list[str]]] = [
    ("lint", [PY, "-m", "ruff", "check", "."]),
    ("format", [PY, "-m", "ruff", "format", "--check", "."]),
    ("type-check", [PY, "-m", "mypy"]),
    ("comment-lint", [PY, str(SCRIPTS / "comment_lint.py"), str(ROOT)]),
    ("secret-scan", [PY, str(SCRIPTS / "secret_scan.py"), str(ROOT)]),
    ("name-scan", [PY, str(SCRIPTS / "name_scan.py"), str(ROOT)]),
    ("tests", [PY, "-m", "pytest", "-q"]),
]
BASETEMP_ENV = "AGC_BASETEMP"


def run(name: str, command: list[str]) -> bool:
    # Sample: Run "tests" with no test files. Get exit code 5. Return False. Only code 0 passes.
    # Sample: AGC_BASETEMP is set to a folder. The tests run with --basetemp and that folder.
    extra = (
        ["--basetemp", os.environ[BASETEMP_ENV]]
        if name == "tests" and BASETEMP_ENV in os.environ
        else []
    )
    code = subprocess.run([*command, *extra], cwd=ROOT, check=False).returncode
    passed = code == 0
    print(f"[{'PASS' if passed else 'FAIL'}] {name} (exit {code})", flush=True)
    return passed


def main(argv: list[str]) -> int:
    selected = set(argv[1:])
    results = [run(name, cmd) for name, cmd in CHECKS if not selected or name in selected]
    print(f"checks: {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
