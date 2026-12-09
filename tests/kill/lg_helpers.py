from __future__ import annotations

import time
from pathlib import Path
from typing import Any, TypedDict

LOTS = ["lot-1", "lot-2"]


class Booking(TypedDict):
    lots: list[str]
    next: int
    bookings: list[str]


def graph_worker(folder: str, name: str, stop_at: str) -> None:
    # Sample: W1 books lot-1, writes W1.hold and waits for the kill. W2 runs the graph to the end.
    from bench.fake_broker import FakeBroker
    from langgraph.graph import END, START, StateGraph

    from agencovery.adapters import open_session
    from agencovery.adapters.langgraph import effect_node, run_graph
    from agencovery.model import EffectClass
    from agencovery.store.sqlite import SqliteStore
    from agencovery.testing.clock import FileClock

    base = Path(folder)
    store = SqliteStore(str(base / "agc.db"), clock=FileClock(base / "clock.txt"))
    broker = FakeBroker(base / "broker.db", keys_supported=True)
    session = open_session(store, tenant="T-ACME", worker=name, code_revisions=["rev-a1"])
    if session is None:
        (base / f"{name}.result").write_text("none", encoding="ascii")
        return

    def book(lot: str, effect_key: str) -> dict[str, Any]:
        broker.book(key=effect_key, lot=lot, shares=100, tenant="T-ACME")
        return {"lot": lot}

    node = effect_node(
        session,
        safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
        tool=book,
        step_of=lambda state: state["lots"][state["next"]],
        kwargs_of=lambda state: {"lot": state["lots"][state["next"]]},
        update_of=lambda state, result: {
            "next": state["next"] + 1,
            "bookings": [*state["bookings"], result["lot"]],
        },
    )

    def hold(marker: str) -> None:
        (base / f"{name}.hold").write_text(marker, encoding="ascii")
        if name == "W1":
            time.sleep(60)

    def book_node(state: Booking) -> dict[str, Any]:
        if stop_at == "before-lot-2" and state["next"] == 1:
            hold("before-lot-2")
        update = node(dict(state))
        if stop_at == "after-lot-1" and update["next"] == 1:
            hold("after-lot-1")
        return update

    def more(state: Booking) -> str:
        return "book" if state["next"] < len(state["lots"]) else END

    builder = StateGraph(Booking)
    builder.add_node("book", book_node)
    builder.add_edge(START, "book")
    builder.add_conditional_edges("book", more, {"book": "book", END: END})
    graph = builder.compile()
    with session:
        final = run_graph(session, graph, {"lots": LOTS, "next": 0, "bookings": []})
        session.end()
    (base / f"{name}.result").write_text(",".join(final["bookings"]), encoding="ascii")
