import json
from typing import Any

import pytest

pytest.importorskip("langgraph", reason="langgraph is not installed (extra langgraph)")

from bench.tau_replay import MODES, calls_of, run_case


def chat() -> list[dict[str, Any]]:
    # Sample: Read order #W2378156. Get a refused cancel. Cancel it. Send a certificate of 54.04.
    def pair(name: str, arguments: dict[str, Any], answer: str) -> list[dict[str, Any]]:
        call = {"id": "0", "function": {"name": name, "arguments": json.dumps(arguments)}}
        return [
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "content": answer, "tool_calls": None},
        ]

    order = {"order_id": "#W2378156"}
    return [
        *pair("get_order_details", order, '{"status": "pending", "price": 54.04}'),
        *pair("cancel_pending_order", {"order_id": "#W1"}, "Error: order not found"),
        *pair("cancel_pending_order", order, '{"status": "cancelled", "price": 54.04}'),
        *pair("send_certificate", {"user_id": "U-7", "amount": 54}, "Certificate sent"),
    ]


class TestTauReplay:
    def test_chat_gives_accepted_calls_only(self) -> None:
        # Sample: The chat has 4 calls and 1 refusal. Get 3 calls. Two of them write.
        assert [(c.name, c.write) for c in calls_of(chat())] == [
            ("get_order_details", False),
            ("cancel_pending_order", True),
            ("send_certificate", True),
        ]

    @pytest.mark.parametrize("crash_at", [1, 2])
    def test_crash_modes(self, crash_at: int) -> None:
        # Sample: Crash after the cancel. LangGraph with no keys cancels twice. Others do it once.
        calls = calls_of(chat())
        later = 2 - crash_at
        assert {mode: run_case(mode, calls, crash_at) for mode in MODES} == {
            "langgraph, target without keys": ("finished", 1, 1, 0),
            "langgraph, target with keys": ("finished", 0, 1, 0),
            "agencovery, target without keys or lookup": ("review", 0, 0, later),
            "agencovery, target with lookup": ("finished", 0, 0, 0),
            "agencovery, target with keys": ("finished", 0, 1, 0),
        }
