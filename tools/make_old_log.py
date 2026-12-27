import sqlite3
import sys
from pathlib import Path

from agencovery.adapters import open_session
from agencovery.model import EffectClass, digest_of
from agencovery.store.sqlite import SqliteStore


def main(argv: list[str]) -> int:
    # Sample: Run with agencovery 0.4.0 and "log_0_4_0.sql". W1 books lot-1, takes a checkpoint,
    # Sample: books lot-2 and stops. The file holds the log as SQL text.
    out = Path(argv[0])
    base = out.with_suffix(".db")
    store = SqliteStore(str(base))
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
    session = open_session(
        store, tenant="T-ACME", worker="W1", code_revisions=["rev-a1"], lease_seconds=5
    )
    if session is None:
        raise SystemExit("no session")

    def book(lot: str) -> dict[str, str]:
        return {"booking": f"BK-{lot}"}

    session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-1")(book)("lot-1")
    session.checkpoint({"next": 1})
    session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-2")(book)("lot-2")
    store.close()
    con = sqlite3.connect(base)
    version = con.execute("PRAGMA user_version").fetchone()[0]
    text = "\n".join([f"PRAGMA user_version = {version};", *con.iterdump()])
    con.close()
    out.write_text(text + "\n", encoding="utf-8", newline="\n")
    base.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
