from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = Path(__file__).with_name("mutation_targets.txt")
SCORE_MIN = 75
RUNNER = "python -m pytest -x -q --assert=plain tests/engine"
COUNTER_RE = re.compile(
    r"(\d+)/(\d+)\s+KILLED\s+(\d+)\s+TIMEOUT\s+(\d+)\s+"
    r"SUSPICIOUS\s+(\d+)\s+SURVIVED\s+(\d+)\s+SKIPPED\s+(\d+)"
)


def target_lines() -> list[str]:
    # Sample: A file with one path and a blank line. Return one path.
    rows: list[str] = []
    for raw in TARGETS.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line:
            rows.append(line)
    return rows


def score_from_text(text: str) -> float | None:
    # Sample: Read "Mutation score: 80.0%". Return 80.0.
    # Sample: Read "10/10 KILLED 8 TIMEOUT 0 SUSPICIOUS 0 SURVIVED 2 SKIPPED 0". Return 80.0.
    matches = list(COUNTER_RE.finditer(text))
    if matches:
        _done, _total, killed, timeout, suspicious, survived, _skipped = (
            int(value) for value in matches[-1].groups()
        )
        evaluated = killed + timeout + suspicious + survived
        return (100.0 * (killed + timeout) / evaluated) if evaluated > 0 else None
    for line in text.splitlines():
        if "score" not in line.lower() or "%" not in line:
            continue
        number = ""
        for char in line:
            if char.isdigit() or (char == "." and number):
                number += char
            elif number:
                break
        if number:
            return float(number)
    return None


def run_one(relative: str) -> int:
    # Sample: mutmut is missing. Print cannot run. Exit 1.
    (ROOT / ".mutmut-cache").unlink(missing_ok=True)
    completed = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "mutmut",
            "run",
            "--CI",
            "--simple-output",
            f"--paths-to-mutate={relative}",
            f"--runner={RUNNER}",
        ],
        cwd=ROOT,
        shell=False,
        check=False,
        capture_output=True,
        text=True,
    )
    print(completed.stdout)
    print(completed.stderr)
    if completed.returncode != 0:
        print(f"mutation cannot run: mutmut exit {completed.returncode} for {relative}")
        return 1
    score = score_from_text(completed.stdout + "\n" + completed.stderr)
    if score is None:
        print(f"mutation cannot run: no score for {relative}")
        return 1
    print(f"mutation score: {relative} {score:.2f}")
    if score < SCORE_MIN:
        print(f"mutation gate failed: {relative} is below {SCORE_MIN}")
        return 1
    return 0


def main() -> int:
    # Sample: fold.py is missing. Print mutation skip. Exit 0.
    present: list[str] = []
    for relative in target_lines():
        if (ROOT / relative).is_file():
            present.append(relative)
        else:
            print(f"mutation skip: missing {relative}")
    if not present:
        print("mutation job skipped every target")
        return 0
    code = 0
    for relative in present:
        if run_one(relative) != 0:
            code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
