from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from agencovery.adapters.aio import async_effect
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


def async_effect_node(
    session: Session,
    *,
    safety_class: EffectClass,
    tool: Callable[..., Awaitable[Any]],
    step_of: Callable[[State], str],
    kwargs_of: Callable[[State], Mapping[str, Any]],
    update_of: Callable[[State, dict[str, Any]], State],
    reserve_micro_usd: int = 0,
) -> Callable[[State], Awaitable[State]]:
    # Sample: Wrap async book(lot, shares). Two nodes book lot-1 and lot-2 at the same time.
    wrapped = async_effect(session, safety_class, reserve_micro_usd=reserve_micro_usd)(tool)

    async def node(state: State) -> State:
        # Sample: State next=0 gives step "lot-1". The update holds the booking and next=1.
        step = step_of(state)
        if not isinstance(step, str) or step == "":
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "step key needed")
        kwargs = dict(kwargs_of(state))
        kwargs[STEP_ARGUMENT] = step
        return update_of(state, await wrapped(**kwargs))

    return node


async def _finish(call: Callable[[], Any]) -> None:
    # Sample: Cancel during a checkpoint. The checkpoint ends first. Then raise CancelledError.
    job = asyncio.ensure_future(asyncio.to_thread(call))
    interrupted: asyncio.CancelledError | None = None
    while not job.done():
        try:
            await asyncio.wait([job])
        except asyncio.CancelledError as error:
            interrupted = error
    if interrupted is not None:
        job.exception()
        raise interrupted
    job.result()


async def arun_graph(session: Session, graph: Any, state: State) -> State:
    # Sample: Run an async graph with next=0. Checkpoint after each step. A restart reads next=1.
    # Sample: Lot-1 and lot-2 run in one step. The checkpoint comes after both receipts.
    restored = session.restored_state()
    current: State = dict(restored) if restored is not None else dict(state)
    last = current
    position = 0
    async for values in graph.astream(current, stream_mode="values"):
        last = dict(values)
        if position > 0:
            await _finish(lambda found=last: session.checkpoint_if_due(found))  # type: ignore[misc]
        position += 1
    return last
