import json
from dataclasses import dataclass
from typing import Any

from agencovery.engine.check import select_batch
from agencovery.engine.status import RunStatus
from agencovery.model import EventKind
from agencovery.ports import RunStore


@dataclass(frozen=True)
class RunLine:
    run_id: str
    principal: str
    revision: str
    health: str
    percent: int | None
    resumes: int
    resolved_by: list[str]


def build_report(
    store: RunStore,
    items: list[RunStatus],
    batch: str | None,
    now: str,
    principal: str | None = None,
) -> dict[str, Any]:
    # Sample: 10 runs, 1 resolved by O-7. The report has 10 lines and O-7 on one line.
    chosen = select_batch(items, batch, principal)
    lines: list[RunLine] = []
    for item in chosen:
        events = store.read_events(item.run_id, tenant=item.tenant)
        actors = [
            str(e.body.get("actor"))
            for e in events
            if e.kind == EventKind.REVIEW_RESOLVED and e.body.get("actor")
        ]
        percent = None if item.progress is None else item.progress.percent
        lines.append(
            RunLine(
                item.run_id,
                item.principal,
                item.code_revision,
                item.health,
                percent,
                item.resumes,
                actors,
            )
        )
    counts: dict[str, int] = {}
    for line in lines:
        counts[line.health] = counts.get(line.health, 0) + 1
    return {
        "generated_at": now,
        "batch": batch or "all",
        "agent": principal or "all",
        "runs": len(lines),
        "counts": counts,
        "resumed_runs": sum(1 for line in lines if line.resumes > 0),
        "lines": [line.__dict__ for line in lines],
    }


def report_text(body: dict[str, Any]) -> str:
    # Sample: Report for batch eod with 10 runs. Get JSON text with sorted keys.
    return json.dumps(body, sort_keys=True, indent=1)
