import json
import shlex
import subprocess
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from agencovery.engine.status import CRASHED, REVIEW, RunStatus

OK = 0
WARNING = 1
ALERT = 2
LEVEL_NAMES = {OK: "OK", WARNING: "WARNING", ALERT: "ALERT"}
HEALTH_NAMES = ("DONE", "WORKING", "CRASHED", "NOT_STARTED", "NEEDS_REVIEW", "STOPPED")


@dataclass(frozen=True)
class CheckLimits:
    max_crashed: int = 0
    max_review: int = 0


@dataclass(frozen=True)
class CheckResult:
    level: int
    counts: dict[str, int]
    problems: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return LEVEL_NAMES[self.level]


def select_batch(
    items: Iterable[RunStatus], prefix: str | None, principal: str | None = None
) -> list[RunStatus]:
    # Sample: Prefix "rev-eod-". Runs rev-eod-01 and rev-px-01 give only rev-eod-01.
    # Sample: Principal "A-PX". Runs of A-BOOKER and A-PX give only the runs of A-PX.
    return [
        i
        for i in items
        if (not prefix or i.code_revision.startswith(prefix))
        and (not principal or i.principal == principal)
    ]


def check_runs(items: Iterable[RunStatus], limits: CheckLimits) -> CheckResult:
    # Sample: 10 runs, 2 CRASHED, limit 0. Get level ALERT and 1 problem line.
    # Sample: 10 runs, 1 NEEDS_REVIEW, limit 0. Get level WARNING.
    counts = Counter(i.health for i in items)
    level = OK
    problems: list[str] = []
    if counts[CRASHED] > limits.max_crashed:
        level = ALERT
        problems.append(f"CRASHED {counts[CRASHED]} is over the limit {limits.max_crashed}")
    if counts[REVIEW] > limits.max_review:
        level = max(level, WARNING)
        problems.append(f"NEEDS_REVIEW {counts[REVIEW]} is over the limit {limits.max_review}")
    return CheckResult(level, {name: counts[name] for name in HEALTH_NAMES}, problems)


def as_text(result: CheckResult, batch: str | None) -> str:
    # Sample: Level ALERT with 2 CRASHED. Get "ALERT batch=all DONE=8 ... CRASHED=2 ...".
    counts = " ".join(f"{k}={v}" for k, v in result.counts.items())
    lines = [f"{result.name} batch={batch or 'all'} {counts}"]
    lines += [f"  {problem}" for problem in result.problems]
    return "\n".join(lines)


def as_json(result: CheckResult, batch: str | None) -> str:
    # Sample: Level OK and 10 DONE. Get JSON with level 0, name OK and counts.
    body = {"level": result.level, "name": result.name, "batch": batch, "counts": result.counts}
    return json.dumps({**body, "problems": result.problems}, sort_keys=True)


def as_prometheus(result: CheckResult, batch: str | None) -> str:
    # Sample: 2 CRASHED in batch eod. Get agencovery_runs{batch="eod",health="CRASHED"} 2.
    label = (batch or "all").replace('"', "")
    lines = ["# TYPE agencovery_runs gauge"]
    lines += [
        f'agencovery_runs{{batch="{label}",health="{name}"}} {count}'
        for name, count in result.counts.items()
    ]
    lines += [
        "# TYPE agencovery_check_level gauge",
        f'agencovery_check_level{{batch="{label}"}} {result.level}',
    ]
    return "\n".join(lines)


def alert_command(template: str, result: CheckResult, batch: str | None) -> list[str]:
    # Sample: Template "notify --level {level}" with ALERT. Get ["notify", "--level", "ALERT"].
    fields = {
        "level": result.name,
        "batch": batch or "all",
        "crashed": str(result.counts[CRASHED]),
        "review": str(result.counts[REVIEW]),
    }
    return [word.format(**fields) for word in shlex.split(template)]


def run_alert(template: str, result: CheckResult, batch: str | None) -> int:
    # Sample: Level WARNING. Start the alert command. Return its exit code.
    if result.level == OK:
        return 0
    return subprocess.run(alert_command(template, result, batch), check=False).returncode  # noqa: S603
