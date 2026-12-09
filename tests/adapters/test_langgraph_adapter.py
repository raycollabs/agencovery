from __future__ import annotations

from typing import Any

import pytest

from agencovery.adapters import open_session
from agencovery.adapters.langgraph import effect_node
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, digest_of
from agencovery.store.memory import MemoryStore


def open_one() -> tuple[Any, list[str]]:
    # Sample: Make run R-TRADE-0042 for T-ACME and open a session as W1. The ledger is empty.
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
    return session, []


def make_node(session: Any, ledger: list[str], step: str) -> Any:
    # Sample: A node books the lot in the state under the given step. The ledger gains the lot.
    def book(lot: str) -> dict[str, Any]:
        ledger.append(lot)
        return {"lot": lot}

    return effect_node(
        session,
        safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
        tool=book,
        step_of=lambda state: step,
        kwargs_of=lambda state: {"lot": state["lots"][state["next"]]},
        update_of=lambda state, result: {"next": state["next"] + 1, "last": result["lot"]},
    )


def test_effect_node_refuses_an_empty_step() -> None:
    # Sample: The step function gives "". The node raises BAD_ARGUMENT. The ledger stays empty.
    session, ledger = open_one()
    node = make_node(session, ledger, "")
    with pytest.raises(AgencoveryError) as caught:
        node({"lots": ["lot-1"], "next": 0})
    assert caught.value.code == ErrorCode.BAD_ARGUMENT
    assert ledger == []


def test_effect_node_returns_the_update_for_the_state() -> None:
    # Sample: State next=0 with lot-1. The update holds next=1 and last "lot-1". One booking.
    session, ledger = open_one()
    node = make_node(session, ledger, "lot-1")
    update = node({"lots": ["lot-1", "lot-2"], "next": 0})
    assert update == {"next": 1, "last": "lot-1"}
    assert node({"lots": ["lot-1", "lot-2"], "next": 0}) == update
    assert ledger == ["lot-1"]
