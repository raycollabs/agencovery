from collections.abc import Callable
from pathlib import Path
from typing import Any

from agencovery.adapters import Session
from agencovery.demo.broker import FakeBroker
from agencovery.demo.model import ScriptedModel
from agencovery.engine.effects import EffectResult
from agencovery.model import EffectClass

TENANT = "T-ACME"
CODE_REVISION = "rev-a1"
SPEC = "S-TRADE-CASH"
LOT_SHARES = 100
REPLIES = ["Book lot-1 of 100 shares, then lot-2 of 100 shares."]
GATES = "DESIGN accepted\nPLAN accepted\nrule DR-7 lot size 100\n"


def run_trade_booking(
    session: Session,
    broker: FakeBroker,
    model: ScriptedModel,
    workspace: Path,
    after_booking: Callable[[str], None] | None = None,
) -> None:
    # Sample: W1 books lot-1 and dies. W2 restores turn 1, books lot-1 again and lot-2. Two rows.
    state = session.restored_state() or {"turn": 0}
    workspace.mkdir(parents=True, exist_ok=True)
    note = workspace / "booking.md"

    def read_rule() -> dict[str, Any]:
        return {"rule": "DR-7", "lot_size": LOT_SHARES}

    def plan() -> EffectResult:
        return EffectResult({"reply": model.run(1)[0][0]})

    def write_note(text: str) -> dict[str, Any]:
        note.write_text(text, encoding="utf-8")
        return {"bytes": len(text)}

    def book(lot: str, shares: int, effect_key: str) -> dict[str, Any]:
        booking = broker.book(key=effect_key, lot=lot, shares=shares, tenant=TENANT)
        if after_booking is not None:
            after_booking(lot)
        return {"booking": booking, "lot": lot}

    run_read = session.effect(EffectClass.PURE_READ, step="read-dr-7")(read_rule)
    run_plan = session.effect(EffectClass.MODEL_CALL, step="plan")(plan)
    run_write = session.effect(EffectClass.LOCAL_WRITE, step="write-note")(write_note)
    run_book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT)(book)
    if state["turn"] < 1:
        run_read()
        run_plan()
        run_write(GATES)
        session.checkpoint({"turn": 1})
    if state["turn"] < 2:
        run_book("lot-1", LOT_SHARES, _step="lot-1")  # type: ignore[call-arg]
        session.checkpoint({"turn": 2})
    run_book("lot-2", LOT_SHARES, _step="lot-2")  # type: ignore[call-arg]
    run_write(GATES + "lot-1 booked\nlot-2 booked\n")
    session.end()
