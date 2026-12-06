from enum import StrEnum

from agencovery.model.errors import AgencoveryError, ErrorCode


class RunState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RECOVERING = "RECOVERING"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    LOST = "LOST"


END_STATES = frozenset({RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED, RunState.LOST})
WAIT_STATES = frozenset({RunState.PENDING, RunState.NEEDS_REVIEW})
ACTIVE_STATES = frozenset({RunState.RUNNING, RunState.RECOVERING})

TRANSITIONS: dict[RunState, frozenset[RunState]] = {
    RunState.PENDING: frozenset({RunState.RUNNING, RunState.RECOVERING, RunState.CANCELLED}),
    RunState.RUNNING: frozenset(
        {
            RunState.PENDING,
            RunState.SUCCEEDED,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.NEEDS_REVIEW,
            RunState.RECOVERING,
            RunState.LOST,
        }
    ),
    RunState.RECOVERING: frozenset(
        {
            RunState.PENDING,
            RunState.RUNNING,
            RunState.RECOVERING,
            RunState.NEEDS_REVIEW,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.LOST,
        }
    ),
    RunState.NEEDS_REVIEW: frozenset({RunState.PENDING, RunState.FAILED, RunState.CANCELLED}),
    RunState.SUCCEEDED: frozenset(),
    RunState.FAILED: frozenset(),
    RunState.CANCELLED: frozenset(),
    RunState.LOST: frozenset(),
}


def check_transition(old: RunState, new: RunState) -> None:
    # Sample: Move SUCCEEDED to RUNNING. Raise ILLEGAL_TRANSITION. Move PENDING to RUNNING. Return.
    if new not in TRANSITIONS[old]:
        raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, f"{old.value} to {new.value}")
