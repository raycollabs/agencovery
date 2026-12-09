from __future__ import annotations

import time
from pathlib import Path
from typing import Any

LOTS = ["lot-1", "lot-2"]


def agent_worker(folder: str, name: str, stop_at: str) -> None:
    # Sample: W1 books lot-1, writes W1.hold and waits for the kill. W2 runs the agent to the end.
    from bench.fake_broker import FakeBroker
    from deepagents import create_deep_agent
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, BaseMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    from agencovery.adapters import open_session
    from agencovery.adapters.deepagents import StepCounter, effect_tool, run_agent
    from agencovery.model import EffectClass
    from agencovery.store.sqlite import SqliteStore
    from agencovery.testing.clock import FileClock

    class ScriptedModel(BaseChatModel):
        # Sample: Count the AI messages in the chat. Answer with the scripted step of that number.
        @property
        def _llm_type(self) -> str:
            return "scripted"

        def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
            # Sample: Binding tools returns the same scripted model.
            return self

        def _generate(
            self, messages: list[BaseMessage], stop: list[str] | None = None, **kwargs: Any
        ) -> ChatResult:
            # Sample: With 0 AI messages ask for book lot-1. With 1 ask for lot-2. With 2 say done.
            turn = sum(1 for message in messages if isinstance(message, AIMessage))
            if turn < len(LOTS):
                call = {
                    "name": "book",
                    "args": {"lot": LOTS[turn], "shares": 100},
                    "id": f"call-{turn}-{time.monotonic_ns()}",
                    "type": "tool_call",
                }
                reply = AIMessage(content="", tool_calls=[call])
            else:
                reply = AIMessage(content="done")
            return ChatResult(generations=[ChatGeneration(message=reply)])

    base = Path(folder)
    store = SqliteStore(str(base / "agc.db"), clock=FileClock(base / "clock.txt"))
    broker = FakeBroker(base / "broker.db", keys_supported=True)
    session = open_session(store, tenant="T-ACME", worker=name, code_revisions=["rev-a1"])
    if session is None:
        (base / f"{name}.result").write_text("none", encoding="ascii")
        return

    def hold(marker: str) -> None:
        (base / f"{name}.hold").write_text(marker, encoding="ascii")
        if name == "W1":
            time.sleep(60)

    def book(lot: str, shares: int, effect_key: str) -> dict[str, Any]:
        """Book a lot of shares at the broker."""
        if stop_at == "before-lot-2" and lot == "lot-2":
            hold("before-lot-2")
        broker.book(key=effect_key, lot=lot, shares=shares, tenant="T-ACME")
        if stop_at == "after-lot-1" and lot == "lot-1":
            hold("after-lot-1")
        return {"lot": lot, "shares": shares}

    counter = StepCounter()
    tool = effect_tool(session, EffectClass.EXTERNAL_IDEMPOTENT, book, counter=counter)
    agent = create_deep_agent(model=ScriptedModel(), tools=[tool])
    with session:
        final = run_agent(
            session,
            agent,
            {"messages": [{"role": "user", "content": "Book lot-1 and lot-2 of B-77."}]},
            counter=counter,
        )
        session.end()
    (base / f"{name}.result").write_text(str(len(final["messages"])), encoding="ascii")
