from dataclasses import dataclass
from datetime import datetime

from agencovery.engine.progress import Progress, progress_of
from agencovery.model import ACTIVE_STATES, AgencoveryError, ErrorCode, RunState
from agencovery.model.digest import parse_rfc3339
from agencovery.ports import RunStore

DONE = "DONE"
WORKING = "WORKING"
CRASHED = "CRASHED"
WAITING_START = "NOT_STARTED"
REVIEW = "NEEDS_REVIEW"
STOPPED = "STOPPED"


@dataclass(frozen=True)
class RunStatus:
    run_id: str
    tenant: str
    code_revision: str
    state: str
    health: str
    generation: int
    resumes: int
    last_kind: str
    last_seq: int
    progress: Progress | None
    effects_total: int
    effects_open: int
    principal: str = ""


def health_of(state: RunState, lease_until: str | None, now: datetime) -> str:
    # Sample: RUNNING with a lease that ended 10 s ago gives CRASHED. A live lease gives WORKING.
    if state == RunState.SUCCEEDED:
        return DONE
    if state == RunState.PENDING:
        return WAITING_START
    if state == RunState.NEEDS_REVIEW:
        return REVIEW
    if state in ACTIVE_STATES:
        ended = lease_until is None or parse_rfc3339(lease_until) < now
        return CRASHED if ended else WORKING
    return STOPPED


def describe_run(store: RunStore, tenant: str, run_id: str, now: datetime) -> RunStatus:
    # Sample: Run J-5 stopped at step 5 of 10 with an old lease. Get CRASHED and 50 percent.
    run = store.get_run(run_id, tenant=tenant)
    events = store.read_events(run_id, tenant=tenant)
    effects = store.read_effects(run_id, tenant=tenant)
    open_ones = [e for e in effects if e.state.value == "INTENT"]
    return RunStatus(
        run_id=run.run_id,
        tenant=run.tenant,
        code_revision=run.code_revision,
        state=run.state.value,
        health=health_of(run.state, run.lease_until, now),
        generation=run.generation,
        resumes=run.resume_count,
        last_kind=events[-1].kind if events else "-",
        last_seq=run.last_seq,
        progress=progress_of(events),
        effects_total=len(effects),
        effects_open=len(open_ones),
        principal=run.principal,
    )


def check_recoverable(status: RunStatus) -> None:
    # Sample: A CRASHED run passes. A WORKING run raises RUN_NOT_RECOVERABLE with detail "WORKING".
    if status.health not in (CRASHED, WAITING_START):
        raise AgencoveryError(ErrorCode.RUN_NOT_RECOVERABLE, status.health)
