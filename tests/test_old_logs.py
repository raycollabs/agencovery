from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from agencovery.adapters import open_session
from agencovery.model import EffectClass, RunState
from agencovery.store.sqlite import SqliteStore

LOGS = Path(__file__).parent / "fixtures" / "old_logs"
VERSIONS = ("0_3_0", "0_4_0", "0_5_0")


def open_log(version: str, folder: Path) -> SqliteStore:
    # Sample: Load log_0_4_0.sql into a new file. The store opens it with its old schema number.
    path = folder / f"{version}.db"
    text = (LOGS / f"log_{version}.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(path)) as con:
        con.executescript(text)
    return SqliteStore(str(path))


@pytest.mark.parametrize("version", VERSIONS)
class TestOldLogs:
    def test_new_version_finishes_an_old_run(self, version: str, tmp_path: Path) -> None:
        # Sample: 0.4.0 booked lot-1, took a checkpoint, booked lot-2 and stopped. W2 resumes.
        # Sample: Lot-2 returns BK-lot-2 with no call. Lot-3 is booked. The run ends SUCCEEDED.
        store = open_log(version, tmp_path)
        session = open_session(store, tenant="T-ACME", worker="W2", code_revisions=["rev-a1"])
        assert session is not None
        assert session.restored_state() == {"next": 1}
        sent: list[str] = []

        def book(lot: str) -> dict[str, Any]:
            sent.append(lot)
            return {"booking": f"BK-{lot}", "price": 54.04}

        again = session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-2")(book)("lot-2")
        fresh = session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-3")(book)("lot-3")
        session.checkpoint({"next": 3})
        session.end()
        assert again == {"booking": "BK-lot-2"}
        assert fresh == {"booking": "BK-lot-3", "price": 54.04}
        assert sent == ["lot-3"]
        assert store.get_run(session.run_id, tenant="T-ACME").state == RunState.SUCCEEDED
        store.verify_chain(session.run_id, tenant="T-ACME")
        store.close()

    def test_new_version_verifies_an_old_chain(self, version: str, tmp_path: Path) -> None:
        # Sample: Open the log of 0.3.0. The digest chain is valid. The log has 2 receipts.
        store = open_log(version, tmp_path)
        with closing(sqlite3.connect(tmp_path / f"{version}.db")) as con:
            run_id = con.execute("SELECT run_id FROM runs").fetchone()[0]
        store.verify_chain(run_id, tenant="T-ACME")
        events = store.read_events(run_id, tenant="T-ACME")
        assert [e.kind for e in events].count("EFFECT_RECEIPT") == 2
        store.close()
