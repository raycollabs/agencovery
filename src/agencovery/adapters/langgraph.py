from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agencovery.adapters.generic import STEP_ARGUMENT, Session
from agencovery.model import AgencoveryError, EffectClass, ErrorCode

State = dict[str, Any]


def effect_node(
    session: Session,
    *,
    safety_class: EffectClass,
    tool: Callable[..., Any],
    step_of: Callable[[State], str],
    kwargs_of: Callable[[State], Mapping[str, Any]],
    update_of: Callable[[State, dict[str, Any]], State],
    reserve_micro_usd: int = 0,
) -> Callable[[State], State]:
    # Sample: Wrap book(lot, shares). The node books lots[next]. A repeat of lot-1 calls nothing.
    wrapped = session.effect(safety_class, reserve_micro_usd=reserve_micro_usd)(tool)

    def node(state: State) -> State:
        # Sample: State next=0 gives step "lot-1". The update holds the booking and next=1.
        step = step_of(state)
        if not isinstance(step, str) or step == "":
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "step key needed")
        kwargs = dict(kwargs_of(state))
        kwargs[STEP_ARGUMENT] = step
        result = wrapped(**kwargs)
        return update_of(state, result)

    return node


def run_graph(session: Session, graph: Any, state: State) -> State:
    # Sample: Run a graph with next=0. Checkpoint after each booking. A restart reads next=1.
    # Sample: The restored state wins over the start state. The graph then skips done work.
    restored = session.restored_state()
    current: State = dict(restored) if restored is not None else dict(state)
    last = current
    for position, values in enumerate(graph.stream(current, stream_mode="values")):
        last = dict(values)
        # Sample: Position 0 is the input state. A checkpoint there would change the segment.
        if position > 0:
            session.checkpoint_if_due(last)
    return last
