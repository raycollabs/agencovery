"""CSV rows and a JSON summary for the kill harness."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

COLUMNS = (
    "seed",
    "store",
    "fault_point",
    "end_state",
    "broker_count",
    "resume_seconds",
)

_PREFIXES = ("OPENAI_", "ANTHROPIC_", "DEEPSEEK_")


def percentile(values: Sequence[float], pct: int) -> float:
    # Sample: Times 1, 2, 3, 4. percentile at 50 returns 2.5. percentile at 95 returns 3.85.
    ordered = sorted(float(item) for item in values)
    if not ordered:
        raise ValueError("resume_seconds")
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return round(ordered[low] * (1 - frac) + ordered[high] * frac, 6)


def write_csv(path: str | Path, rows: Sequence[Mapping[str, object]]) -> None:
    # Sample: Write 3 seeds. The CSV has a header and 3 rows. Each row has 6 columns.
    with Path(path).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row[name] for name in COLUMNS})


def write_summary(path: str | Path, rows: Sequence[Mapping[str, object]], commit: str) -> None:
    # Sample: Resume times 1, 2, 3, 4. The JSON has p50 2.5, p95 3.85 and one count per end state.
    counts: dict[str, int] = {}
    times: list[float] = []
    for row in rows:
        state = str(row["end_state"])
        counts[state] = counts.get(state, 0) + 1
        times.append(float(str(row["resume_seconds"])))
    body = {
        "commit": commit,
        "counts": counts,
        "p50": percentile(times, 50),
        "p95": percentile(times, 95),
    }
    Path(path).write_text(json.dumps(body, sort_keys=True), encoding="utf-8")


def refuse_if_provider_key(env: Mapping[str, str]) -> None:
    # Sample: DEEPSEEK_API_KEY is set to a fake value. The call raises. The text has no value.
    for name, value in env.items():
        if value == "":
            continue
        upper = name.upper()
        if upper.endswith("_API_KEY") or upper.startswith(_PREFIXES):
            raise RuntimeError("provider key is set")
