from __future__ import annotations

import asyncio
import operator
import threading
import time
from typing import Annotated, Any, TypedDict

import pytest

from agencovery.adapters import Session, open_session
from agencovery.adapters.langgraph import arun_graph, async_effect_node
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, EventKind, digest_of
from agencovery.store.memory import MemoryStore
from agencovery.testing.clock import FileClock

pytest.importorskip("langgraph", reason="langgraph is not installed (extra langgraph)")


class Trade(TypedDict):
    booked: Annotated[list[str], operator.add]


class Turn(TypedDict):
    next: int


def open_as(store: MemoryStore, worker: str) -> Session:
    # Sample: Open run R-TRADE-0042 as W1. After 31 s, open it as W2.
    session = open_session(store, tenant="T-ACME", worker=worker, code_revisions=["rev-a1"])
    assert session is not None
    return session


def store_at(clock: FileClock) -> MemoryStore:
    store = MemoryStore(clock=clock)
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
    return store


def graph_of(session: Session, book: Any) -> Any:
    # Sample: Lot-1 and lot-2 run at the same time. Lot-3 runs after both.
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(Trade)
    for lot in ("lot-1", "lot-2", "lot-3"):
        node = async_effect_node(
            session,
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            tool=book,
            step_of=lambda state, lot=lot: lot,
            kwargs_of=lambda state, lot=lot: {"lot": lot},
            update_of=lambda state, result: {"booked": [result["lot"]]},
        )
        graph.add_node(lot, node)
    graph.add_edge(START, "lot-1")
    graph.add_edge(START, "lot-2")
    graph.add_edge(["lot-1", "lot-2"], "lot-3")
    graph.add_edge("lot-3", END)
    return graph.compile()


class TestAsyncLangGraph:
    def test_parallel_nodes_overlap_and_a_checkpoint_follows(self, tmp_path: Any) -> None:
        # Sample: Lot-1 waits for the start of lot-2. Both end. The log has 2 checkpoints.
        store = store_at(FileClock(tmp_path / "clock.txt"))
        session = open_as(store, "W1")
        begun = {"lot-1": asyncio.Event(), "lot-2": asyncio.Event(), "lot-3": asyncio.Event()}

        async def book(lot: str) -> dict[str, Any]:
            begun[lot].set()
            other = {"lot-1": "lot-2", "lot-2": "lot-1", "lot-3": "lot-3"}[lot]
            await asyncio.wait_for(begun[other].wait(), 10)
            return {"lot": lot, "price": 54.04}

        final = asyncio.run(arun_graph(session, graph_of(session, book), {"booked": []}))
        assert sorted(final["booked"]) == ["lot-1", "lot-2", "lot-3"]
        kinds = [e.kind for e in store.read_events(session.run_id, tenant="T-ACME")]
        assert kinds.count(EventKind.CHECKPOINT) == 2

    def test_second_worker_repeats_no_booking(self, tmp_path: Any) -> None:
        # Sample: W1 books lot-1, takes a checkpoint and stops before lot-2. W2 starts at next=1.
        # Sample: W2 books lot-2 and lot-3. The broker gets each lot one time.
        clock = FileClock(tmp_path / "clock.txt")
        store = store_at(clock)
        sent: list[str] = []

        def loop_graph(session: Session, last: int) -> Any:
            from langgraph.graph import END, START, StateGraph

            async def book(lot: str) -> dict[str, Any]:
                sent.append(lot)
                return {"lot": lot}

            node = async_effect_node(
                session,
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                tool=book,
                step_of=lambda state: f"lot-{state['next'] + 1}",
                kwargs_of=lambda state: {"lot": f"lot-{state['next'] + 1}"},
                update_of=lambda state, result: {"next": state["next"] + 1},
            )
            graph = StateGraph(Turn)
            graph.add_node("book", node)
            graph.add_edge(START, "book")
            graph.add_conditional_edges("book", lambda s: "book" if s["next"] < last else END)
            return graph.compile()

        one = open_as(store, "W1")
        asyncio.run(arun_graph(one, loop_graph(one, 1), {"next": 0}))
        clock.advance(31)
        two = open_as(store, "W2")
        assert two.restored_state() == {"next": 1}
        final = asyncio.run(arun_graph(two, loop_graph(two, 3), {"next": 0}))
        assert final == {"next": 3}
        assert sent == ["lot-1", "lot-2", "lot-3"]

    def test_cancel_lets_the_checkpoint_end(self, tmp_path: Any, monkeypatch: Any) -> None:
        # Sample: Cancel the graph while a checkpoint runs. The checkpoint is in the log.
        store = store_at(FileClock(tmp_path / "clock.txt"))
        session = open_as(store, "W1")
        inside = threading.Event()
        take = session.checkpoint_if_due

        def slow(state: dict[str, Any]) -> Any:
            inside.set()
            time.sleep(0.2)
            return take(state)

        monkeypatch.setattr(session, "checkpoint_if_due", slow)

        async def book(lot: str) -> dict[str, Any]:
            return {"lot": lot}

        async def run() -> None:
            job = asyncio.create_task(arun_graph(session, graph_of(session, book), {"booked": []}))
            await asyncio.to_thread(inside.wait, 10)
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job

        asyncio.run(run())
        kinds = [e.kind for e in store.read_events(session.run_id, tenant="T-ACME")]
        assert kinds.count(EventKind.CHECKPOINT) == 1

    def test_empty_step_is_refused(self, tmp_path: Any) -> None:
        # Sample: The step function gives "". Raise BAD_ARGUMENT. The broker gets no call.
        session = open_as(store_at(FileClock(tmp_path / "clock.txt")), "W1")
        sent: list[str] = []

        async def book(lot: str) -> dict[str, Any]:
            sent.append(lot)
            return {"lot": lot}

        node = async_effect_node(
            session,
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            tool=book,
            step_of=lambda state: "",
            kwargs_of=lambda state: {"lot": "lot-1"},
            update_of=lambda state, result: result,
        )
        with pytest.raises(AgencoveryError) as caught:
            asyncio.run(node({}))  # type: ignore[arg-type]
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert sent == []
