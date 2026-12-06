import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts"
PY = sys.executable
NO_TESTS_COLLECTED = 5

CHECKS: list[tuple[str, list[str]]] = [
    ("lint", [PY, "-m", "ruff", "check", "."]),
    ("format", [PY, "-m", "ruff", "format", "--check", "."]),
    ("type-check", [PY, "-m", "mypy"]),
    ("comment-lint", [PY, str(SCRIPTS / "comment_lint.py"), str(ROOT)]),
    ("secret-scan", [PY, str(SCRIPTS / "secret_scan.py"), str(ROOT)]),
    ("name-scan", [PY, str(SCRIPTS / "name_scan.py"), str(ROOT)]),
    ("tests", [PY, "-m", "pytest", "-q"]),
]


def run(name: str, command: list[str]) -> bool:
    # Sample: Run "tests" with no test files. Get exit code 5. Return True.
    code = subprocess.run(command, cwd=ROOT, check=False).returncode
    passed = code == 0 or (name == "tests" and code == NO_TESTS_COLLECTED)
    print(f"[{'PASS' if passed else 'FAIL'}] {name} (exit {code})", flush=True)
    return passed


def main(argv: list[str]) -> int:
    selected = set(argv[1:])
    results = [run(name, cmd) for name, cmd in CHECKS if not selected or name in selected]
    print(f"checks: {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
