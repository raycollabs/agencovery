from __future__ import annotations

import functools
import inspect
import threading
from collections.abc import Callable
from typing import Any

from agencovery.adapters.generic import STEP_ARGUMENT, Session
from agencovery.adapters.numbers import encode_floats
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, digest_of

State = dict[str, Any]


class StepCounter:
    def __init__(self) -> None:
        # Sample: Count "book:ab12" three times. Get 0, 1, 2. Reset. Get 0 again.
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def next(self, key: str) -> int:
        # Sample: The first call of key "book:ab12" gives 0. The second gives 1.
        with self._lock:
            found = self._counts.get(key, 0)
            self._counts[key] = found + 1
            return found

    def reset(self) -> None:
        # Sample: After a checkpoint the counts start again. The first call gives 0.
        with self._lock:
            self._counts.clear()


def effect_tool(
    session: Session,
    safety_class: EffectClass,
    fn: Callable[..., Any],
    *,
    counter: StepCounter,
    reserve_micro_usd: int = 0,
) -> Callable[..., dict[str, Any]]:
    # Sample: Wrap book(lot, shares). Two calls of book("lot-1", 100) get the steps :0 and :1.
    # Sample: The step holds the tool name, a digest of the arguments and a count in the segment.
    wrapped = session.effect(safety_class, reserve_micro_usd=reserve_micro_usd)(fn)

    @functools.wraps(fn)
    def tool(*args: Any, **kwargs: Any) -> dict[str, Any]:
        # Sample: book("lot-1", 100) gives the step "book:" plus 16 hex characters plus ":0".
        plain = {"args": list(args), "kwargs": dict(kwargs)}
        key = f"{fn.__name__}:{digest_of(encode_floats(plain))[:16]}"
        step = f"{key}:{counter.next(key)}"
        return wrapped(*args, **kwargs, **{STEP_ARGUMENT: step})

    # Sample: The tool takes effect_key. The model sees lot and shares. The adapter adds the key.
    original = inspect.signature(fn)
    visible = [item for name, item in original.parameters.items() if name != "effect_key"]
    tool.__signature__ = original.replace(parameters=visible)  # type: ignore[attr-defined]
    notes = dict(getattr(fn, "__annotations__", {}))
    notes.pop("effect_key", None)
    tool.__annotations__ = notes
    return tool


def _no_floats(value: Any) -> Any:
    # Sample: {"t": 0.5} becomes {"t": "0.5"}. Integers and text stay.
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, list | tuple):
        return [_no_floats(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _no_floats(item) for key, item in value.items()}
    return value


def _messages_api() -> Any:
    # Sample: Without langchain-core installed, raise UNKNOWN_ADAPTER with the install hint.
    try:
        from langchain_core import messages
    except ImportError:
        raise AgencoveryError(
            ErrorCode.UNKNOWN_ADAPTER, "install agencovery[deepagents] for this adapter"
        ) from None
    return messages


def state_to_plain(state: State) -> State:
    # Sample: A state with two messages gives {"messages": [two dicts]} with no float.
    api = _messages_api()
    plain: State = {"messages": _no_floats(api.messages_to_dict(list(state.get("messages", []))))}
    if "todos" in state:
        plain["todos"] = _no_floats(state["todos"])
    return plain


def plain_to_state(plain: State) -> State:
    # Sample: A plain state with a human message and an AI message that asks for book gives both.
    # Sample: A last AI message with tool calls and no answer is dropped. The model asks again.
    api = _messages_api()
    messages = list(api.messages_from_dict(plain.get("messages", [])))
    answered = {m.tool_call_id for m in messages if isinstance(m, api.ToolMessage)}
    if messages and isinstance(messages[-1], api.AIMessage):
        calls = [call["id"] for call in messages[-1].tool_calls]
        if any(call_id not in answered for call_id in calls):
            messages = messages[:-1]
    state: State = {"messages": messages}
    if "todos" in plain:
        state["todos"] = plain["todos"]
    return state


def run_agent(
    session: Session, agent: Any, state: State, *, counter: StepCounter | None = None
) -> State:
    # Sample: Run a deep agent with one user message. Checkpoint after each step after the first.
    # Sample: A restart restores the messages, drops an unanswered tool call and runs on.
    restored = session.restored_state()
    current: State = plain_to_state(restored) if restored is not None else dict(state)
    last = current
    for position, values in enumerate(agent.stream(current, stream_mode="values")):
        last = dict(values)
        if position == 0:
            continue
        record = session.checkpoint_if_due(state_to_plain(last))
        if record is not None and counter is not None:
            counter.reset()
    return last
