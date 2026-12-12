from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agencovery.adapters import Session
from agencovery.model import EffectClass

Action = Callable[[], dict[str, Any]]


@dataclass(frozen=True)
class SagaStep:
    name: str
    action: Action
    undo: Action
    safety_class: EffectClass = EffectClass.EXTERNAL_IDEMPOTENT


@dataclass(frozen=True)
class SagaResult:
    done: list[str]
    failed: str | None
    undone: list[str]


class Saga:
    def __init__(self, session: Session) -> None:
        # Sample: Make a saga with steps book, reserve-cash. Run it. Both steps run once.
        self.session = session
        self.steps: list[SagaStep] = []

    def add(self, step: SagaStep) -> "Saga":
        # Sample: Add step "book" with its undo step. Get the same saga to chain more steps.
        self.steps.append(step)
        return self

    def run(self) -> SagaResult:
        # Sample: Step 2 of 3 fails. Run the undo of step 1. Get failed "reserve-cash".
        # Sample: A crash happens during the undo. The next worker finishes it. Each undo runs once.
        state = self.session.restored_state() or {}
        failed = state.get("saga_failed") if state.get("saga") == "undoing" else None
        done: list[str] = []
        if failed is None:
            for step in self.steps:
                try:
                    self.session.effect(step.safety_class, step=f"do-{step.name}")(step.action)()
                except Exception:
                    failed = step.name
                    self.session.checkpoint({"saga": "undoing", "saga_failed": failed})
                    break
                done.append(step.name)
            if failed is None:
                return SagaResult(done, None, [])
        else:
            done = [s.name for s in self.steps[: [s.name for s in self.steps].index(failed)]]
        undone: list[str] = []
        by_name = {s.name: s for s in self.steps}
        for name in reversed(done):
            step = by_name[name]
            self.session.effect(step.safety_class, step=f"undo-{name}")(step.undo)()
            undone.append(name)
        return SagaResult(done, failed, undone)
