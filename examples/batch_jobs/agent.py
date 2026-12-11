from collections.abc import Callable
from typing import Any

from bench.fake_broker import FakeBroker

from agencovery.adapters import Session
from agencovery.engine.progress import record_progress
from agencovery.model import EffectClass

TENANT = "T-JOBS"
STEPS = 10
SHARES = 100


def revision_of(number: int) -> str:
    # Sample: Job 3 gets the revision "rev-job-03". A worker with that revision claims only job 3.
    return f"rev-job-{number:02d}"


def run_job(
    session: Session,
    broker: FakeBroker,
    job: int,
    steps: int = STEPS,
    after_step: Callable[[int], None] | None = None,
) -> None:
    # Sample: Job 5 dies after step 5. A new worker restores done=5 and books steps 6 to 10 only.
    state = session.restored_state() or {"done": 0}
    lease = session.result.lease

    def book(lot: str, effect_key: str) -> dict[str, Any]:
        row = broker.book(key=effect_key, lot=lot, shares=SHARES, tenant=f"{TENANT}-{job:02d}")
        return {"row": row, "lot": lot}

    run_book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT)(book)
    for number in range(int(state["done"]) + 1, steps + 1):
        run_book(f"job{job:02d}-step{number:02d}", _step=f"step-{number}")  # type: ignore[call-arg]
        session.checkpoint({"done": number})
        record_progress(lease, number, steps)
        if after_step is not None:
            after_step(number)
    session.end()
