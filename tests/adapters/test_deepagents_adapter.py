from __future__ import annotations

import inspect
from typing import Any

import pytest

pytest.importorskip("langchain_core", reason="langchain-core is not installed (extra deepagents)")

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agencovery.adapters import open_session
from agencovery.adapters.deepagents import (
    StepCounter,
    effect_tool,
    plain_to_state,
    state_to_plain,
)
from agencovery.model import EffectClass, digest_of
from agencovery.store.memory import MemoryStore


def one_session() -> Any:
    # Sample: Make run R-TRADE-0042 for T-ACME and open a session as W1.
    store = MemoryStore()
    store.create_run(
        tenant="T-ACME",
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision="rev-a1",
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    session = open_session(store, tenant="T-ACME", worker="W1", code_revisions=["rev-a1"])
    if session is None:
        raise AssertionError("session")
    return session


def test_step_counter_counts_per_key_and_resets() -> None:
    # Sample: Count "book:a" 3 times. Get 0, 1, 2. Count "book:b" once. Get 0. Reset. Get 0.
    counter = StepCounter()
    assert [counter.next("book:a") for _ in range(3)] == [0, 1, 2]
    assert counter.next("book:b") == 0
    counter.reset()
    assert counter.next("book:a") == 0


def test_tool_hides_effect_key_and_books_the_same_call_once() -> None:
    # Sample: The tool takes effect_key. Its signature shows lot only. Two equal calls give 1 row.
    session = one_session()
    rows: list[str] = []

    def book(lot: str, effect_key: str) -> dict[str, Any]:
        rows.append(effect_key)
        return {"lot": lot}

    counter = StepCounter()
    tool = effect_tool(session, EffectClass.EXTERNAL_IDEMPOTENT, book, counter=counter)
    assert list(inspect.signature(tool).parameters) == ["lot"]
    first = tool("lot-1")
    counter.reset()
    second = tool("lot-1")
    assert first == second == {"lot": "lot-1"}
    assert len(rows) == 1


def test_tool_accepts_a_decimal_argument() -> None:
    # Sample: Refund 54.04. The tool gets 54.04 and returns it.
    session = one_session()

    def refund(amount: float) -> dict[str, Any]:
        return {"amount": amount}

    tool = effect_tool(session, EffectClass.EXTERNAL_IDEMPOTENT, refund, counter=StepCounter())
    assert tool(54.04) == {"amount": 54.04}


def test_two_equal_calls_in_one_segment_get_two_steps() -> None:
    # Sample: Call book("lot-1") twice with no reset. The broker gets 2 rows with 2 keys.
    session = one_session()
    rows: list[str] = []

    def book(lot: str, effect_key: str) -> dict[str, Any]:
        rows.append(effect_key)
        return {"lot": lot}

    tool = effect_tool(session, EffectClass.EXTERNAL_IDEMPOTENT, book, counter=StepCounter())
    tool("lot-1")
    tool("lot-1")
    assert len(rows) == 2
    assert rows[0] != rows[1]


def test_plain_state_round_trip_drops_an_unanswered_tool_call() -> None:
    # Sample: Chat: human, AI asks book, no answer. The restored chat holds the human message only.
    call = {"name": "book", "args": {"lot": "lot-1"}, "id": "c-1", "type": "tool_call"}
    state = {
        "messages": [HumanMessage(content="Book lot-1."), AIMessage(content="", tool_calls=[call])]
    }
    restored = plain_to_state(state_to_plain(state))
    assert [type(m).__name__ for m in restored["messages"]] == ["HumanMessage"]


def test_plain_state_round_trip_keeps_an_answered_tool_call_and_has_no_float() -> None:
    # Sample: Chat: human, AI asks book, tool answers. All 3 stay. A float in metadata is text.
    call = {"name": "book", "args": {"lot": "lot-1"}, "id": "c-1", "type": "tool_call"}
    reply = AIMessage(content="", tool_calls=[call], response_metadata={"latency": 0.5})
    state = {
        "messages": [
            HumanMessage(content="Book lot-1."),
            reply,
            ToolMessage(content="ok", tool_call_id="c-1"),
        ]
    }
    plain = state_to_plain(state)
    assert plain["messages"][1]["data"]["response_metadata"] == {"latency": "0.5"}
    assert len(plain_to_state(plain)["messages"]) == 3
