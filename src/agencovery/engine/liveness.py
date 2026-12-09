import contextlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from agencovery.model import ACTIVE_STATES, AgencoveryError, ErrorCode, EventKind
from agencovery.model.digest import parse_rfc3339, rfc3339
from agencovery.ports import RunStore

HANG_NOTE_KIND = "engine.hang"
PROGRESS_KINDS = frozenset(
    {
        EventKind.CLAIMED.value,
        EventKind.RESUMED.value,
        EventKind.RESTORED.value,
        EventKind.EFFECT_RECEIPT.value,
        EventKind.EFFECT_RESOLVED.value,
        EventKind.CHECKPOINT.value,
    }
)
Hint = Callable[[str, str], None]


@dataclass
class LivenessReport:
    hung: list[tuple[str, str]] = field(default_factory=list)
    unmarked: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def check_liveness(
    store: RunStore,
    runs: Iterable[tuple[str, str]],
    *,
    now: datetime,
    window_seconds: int,
    hint: Hint | None = None,
) -> LivenessReport:
    # Sample: R-TRADE-0042 is RUNNING. Last receipt is 400 s old. Window 300 s. Mark it.
    # Sample: R-TRADE-0043 is WAITING for gate G-1 for 2 hours. Skip it. It is not hung.
    # Sample: Window is 0. Raise BAD_ARGUMENT.
    if window_seconds <= 0:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "window_seconds")
    report = LivenessReport()
    limit = now - timedelta(seconds=window_seconds)
    for tenant, run_id in runs:
        run = store.get_run(run_id, tenant=tenant)
        if run.state not in ACTIVE_STATES:
            report.skipped.append((tenant, run_id))
            continue
        events = store.read_events(run_id, tenant=tenant)
        stamps = [parse_rfc3339(e.at) for e in events if e.kind in PROGRESS_KINDS]
        last = max(stamps) if stamps else parse_rfc3339(run.created_at)
        if last > limit:
            continue
        keys = [e.effect_key for e in events if e.effect_key is not None]
        if not keys:
            report.unmarked.append((tenant, run_id))
            continue
        body = {"last_progress_at": rfc3339(last), "window_seconds": window_seconds}
        try:
            store.append_note(
                run_id, run.generation, tenant=tenant, app_kind=HANG_NOTE_KIND, body=body
            )
            store.mark_review(
                run_id,
                run.generation,
                tenant=tenant,
                effect_key=keys[-1],
                code=ErrorCode.WORKER_ERROR,
            )
        except AgencoveryError as error:
            if error.code not in {ErrorCode.STALE_GENERATION, ErrorCode.ILLEGAL_TRANSITION}:
                raise
            continue
        report.hung.append((tenant, run_id))
        if hint is not None:
            with contextlib.suppress(Exception):
                hint(tenant, run_id)
    return report
