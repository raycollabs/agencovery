import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from bench.fake_broker import FakeBroker

from agencovery.adapters import Session
from agencovery.engine.progress import record_progress
from agencovery.model import EffectClass

KILL_WAIT_SECONDS = 120.0
STEPS = 3
Hook = Callable[[str, str], None]


def make_hook(root: Path, die: str | None) -> Hook:
    # Sample: die="K-005:after-book". At K-005 after the booking write a marker and wait.
    def hook(trade_id: str, point: str) -> None:
        if die == f"{trade_id}:{point}":
            (root / f"kill-{trade_id}.marker").write_text(die, encoding="utf-8")
            time.sleep(KILL_WAIT_SECONDS)

    return hook


def book_trade(
    session: Session, con: psycopg.Connection, broker: FakeBroker, trade_id: str, hook: Hook
) -> None:
    # Sample: Trade K-005, 1 lot of 100. Validate, book once, mark BOOKED. Progress 3 of 3.
    lease = session.result.lease

    def validate() -> dict[str, Any]:
        row = con.execute(
            "SELECT lots, lot_size, stored_shares FROM trade WHERE id = %s", (trade_id,)
        ).fetchone()
        if row is None or row[0] * row[1] != row[2]:
            raise ValueError(f"trade {trade_id} is not valid")
        return {"shares": int(row[2])}

    def book(shares: int, effect_key: str) -> dict[str, Any]:
        row = broker.book(key=effect_key, lot=trade_id, shares=shares, tenant="T-TRADING")
        hook(trade_id, "after-book")
        return {"booking": row}

    def mark() -> dict[str, Any]:
        con.execute("UPDATE trade SET status = 'BOOKED' WHERE id = %s", (trade_id,))
        return {"status": "BOOKED"}

    check = session.effect(EffectClass.PURE_READ, step="validate")(validate)
    place = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="book")(book)
    record = session.effect(EffectClass.LOCAL_WRITE, step="mark")(mark)
    shares = int(check()["shares"])
    record_progress(lease, 1, STEPS)
    place(shares)
    session.checkpoint({"booked": True})
    record_progress(lease, 2, STEPS)
    record()
    record_progress(lease, 3, STEPS)
    session.end()
