from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = ("model", "engine", "store")
PACKAGES = tuple(
    name
    for name in CANDIDATES
    if (ROOT / "src" / "agencovery" / name).is_dir()
    or (ROOT / "src" / "agencovery" / f"{name}.py").is_file()
)
LINE_MIN = 90.0
BRANCH_MIN = 85.0


def percent(covered: int, total: int) -> float | None:
    # Sample: 9 covered lines of 10. The result is 90.0.
    if total == 0:
        return None
    return 100.0 * covered / total


def package_name(filename: str) -> str | None:
    # Sample: Path src/agencovery/model/types.py. The package is model.
    norm = filename.replace("\\", "/")
    for name in PACKAGES:
        if f"/agencovery/{name}/" in norm or norm.endswith(f"/agencovery/{name}.py"):
            return name
    return None


def evaluate(report: dict[str, object]) -> int:
    # Sample: No package folder exists. Print cannot run. Exit 1.
    if not PACKAGES:
        print("coverage gate cannot run: no package folder exists")
        return 1
    files = report.get("files", {})
    totals: dict[str, list[int]] = {name: [0, 0, 0, 0] for name in PACKAGES}
    if isinstance(files, dict):
        for filename, info in files.items():
            name = package_name(str(filename))
            if name is None or not isinstance(info, dict):
                continue
            summary = info.get("summary", {})
            if not isinstance(summary, dict):
                continue
            bucket = totals[name]
            bucket[0] += int(summary.get("num_statements", 0))
            bucket[1] += int(summary.get("covered_lines", 0))
            bucket[2] += int(summary.get("num_branches", 0))
            bucket[3] += int(summary.get("covered_branches", 0))
    failed = False
    for name in PACKAGES:
        source = ROOT / "src" / "agencovery" / name
        statements, covered, branches, covered_branches = totals[name]
        line_value = percent(covered, statements)
        branch_value = percent(covered_branches, branches)
        line_text = "none" if line_value is None else f"{line_value:.2f}"
        branch_text = "none" if branch_value is None else f"{branch_value:.2f}"
        print(
            f"{name}: line {line_text} branch {branch_text} "
            f"statements {statements} branches {branches}"
        )
        if not source.is_dir() or statements == 0:
            print(f"coverage gate cannot run: no measured lines for {name}")
            failed = True
            continue
        if line_value is None or line_value < LINE_MIN:
            print(f"coverage gate failed: {name} line is below {LINE_MIN:.0f}")
            failed = True
        if branches == 0:
            print(f"coverage gate cannot run: {name} has no branches")
            failed = True
        elif branch_value is None or branch_value < BRANCH_MIN:
            print(f"coverage gate failed: {name} branch is below {BRANCH_MIN:.0f}")
            failed = True
    return 1 if failed else 0


def produce_report() -> int:
    # Sample: pytest exit 5. Write coverage.json. Return 0.
    if importlib.util.find_spec("coverage") is None:
        print("coverage gate cannot run: coverage.py is not installed")
        return 1
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--branch",
            "--source=src/agencovery",
            "-m",
            "pytest",
            "-q",
            "--ignore=.venv",
        ],
        cwd=ROOT,
        shell=False,
        check=False,
    )
    if completed.returncode not in (0, 5):
        print(f"coverage gate cannot run: pytest exit {completed.returncode}")
        return completed.returncode
    written = subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-o", "coverage.json"],
        cwd=ROOT,
        shell=False,
        check=False,
    )
    if written.returncode != 0:
        print("coverage gate cannot run: coverage json failed")
        return written.returncode
    return 0


def main(argv: list[str]) -> int:
    # Sample: Run with no JSON path. Print one line for each existing package.
    if len(argv) > 1:
        report = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        return evaluate(report)
    code = produce_report()
    if code != 0:
        return code
    report_path = ROOT / "coverage.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    finally:
        report_path.unlink(missing_ok=True)
    return evaluate(report)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
