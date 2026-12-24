from __future__ import annotations

import shutil
import sqlite3
import tempfile
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agencovery.model import AgencoveryError, Claim, ErrorCode, RecoveryPolicy, digest_of
from agencovery.registry import Registry
from agencovery.store.sqlite import DESCRIPTOR, SqliteStore
from agencovery.store.sqlite import store as store_module
from agencovery.store.sqlite.migrate import latest_version

TENANT = "T-ACME"
REV = "rev-a1"


@pytest.fixture
def folder() -> Iterator[Path]:
    # Sample: Make a temporary folder. Delete it after the test.
    path = Path(tempfile.mkdtemp(prefix="agc-sqlite-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def db_path(folder: Path) -> str:
    return str(folder / "agc.db")


def make_run(store: SqliteStore, key: str = "trade-0042", revision: str = REV) -> str:
    # Sample: Create run "trade-0042" for T-ACME with revision rev-a1 and cap 100000.
    return store.create_run(
        tenant=TENANT,
        request_key=key,
        spec_digest=digest_of({"spec": key}),
        pins={"model": "scripted-1"},
        code_revision=revision,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="A-BOOKER",
        recovery_policy=RecoveryPolicy.ON,
    )


def test_open_sets_wal_mode_and_schema_version(db_path: str) -> None:
    # Sample: Open a new file. Read journal_mode "wal" and user_version 2.
    store = SqliteStore(db_path)
    try:
        conn = sqlite3.connect(db_path)
        try:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_version()
        finally:
            conn.close()
    finally:
        store.close()


def test_future_schema_version_is_refused(db_path: str) -> None:
    # Sample: Set user_version 99 in the file. Open the store. Get SCHEMA_VERSION_UNKNOWN.
    SqliteStore(db_path).close()
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(AgencoveryError) as caught:
        SqliteStore(db_path)
    assert caught.value.code == ErrorCode.SCHEMA_VERSION_UNKNOWN


def test_reopen_keeps_run_state_and_chain(db_path: str) -> None:
    # Sample: Create and claim R-TRADE-0042. Close. Reopen. Read RUNNING and verify the chain.
    first = SqliteStore(db_path)
    run_id = make_run(first)
    claimed = first.claim(tenant=TENANT, worker="W1", code_revisions=[REV])
    first.close()
    assert claimed is not None
    second = SqliteStore(db_path)
    try:
        view = second.get_run(run_id, tenant=TENANT)
        assert (view.state.value, view.generation, view.owner) == ("RUNNING", 1, "W1")
        second.verify_chain(run_id, tenant=TENANT)
        assert [e.kind for e in second.read_events(run_id, tenant=TENANT)] == [
            "RUN_CREATED",
            "CLAIMED",
        ]
    finally:
        second.close()


def test_failed_flush_rolls_back_the_whole_call(
    db_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Sample: Fail the write of a claim. Get STORE_UNAVAILABLE. Claim again. Get generation 1.
    store = SqliteStore(db_path)
    try:
        make_run(store)

        def broken(*args: object) -> None:
            raise sqlite3.OperationalError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(store_module, "flush_run", broken)
            with pytest.raises(AgencoveryError) as caught:
                store.claim(tenant=TENANT, worker="W1", code_revisions=[REV])
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert caught.value.detail == "OperationalError"
        again = store.claim(tenant=TENANT, worker="W1", code_revisions=[REV])
        assert again is not None and again.run.generation == 1
    finally:
        store.close()


def test_clock_is_read_inside_the_write_transaction(db_path: str) -> None:
    # Sample: Claim R-TRADE-0042. The store clock runs while BEGIN IMMEDIATE is open.
    seen: list[bool] = []
    holder: list[SqliteStore] = []

    def clock() -> datetime:
        if holder:
            seen.append(holder[0]._conn.in_transaction)
        return datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)

    store = SqliteStore(db_path, clock=clock)
    holder.append(store)
    try:
        make_run(store)
        assert store.claim(tenant=TENANT, worker="W1", code_revisions=[REV]) is not None
        assert seen and all(seen)
    finally:
        store.close()


def test_registry_opens_sqlite_url(folder: Path) -> None:
    # Sample: Register store.sqlite. Open "sqlite:///<folder>/agc.db". Create a run. Read it.
    registry = Registry()
    registry.register(DESCRIPTOR)
    store = registry.open_store(f"sqlite:///{(folder / 'agc.db').as_posix()}")
    try:
        run_id = make_run(store)  # type: ignore[arg-type]
        assert store.get_run(run_id, tenant=TENANT).state.value == "PENDING"
    finally:
        store.close()  # type: ignore[attr-defined]


def race(first: SqliteStore, second: SqliteStore, revision: str) -> dict[str, Claim | None]:
    # Sample: W1 and W2 claim revision rev-7 at the same moment. Return both results.
    results: dict[str, Claim | None] = {}
    gate = threading.Barrier(2)

    def attempt(name: str, store: SqliteStore) -> None:
        gate.wait(timeout=30)
        results[name] = store.claim(tenant=TENANT, worker=name, code_revisions=[revision])

    threads = [
        threading.Thread(target=attempt, args=("W1", first)),
        threading.Thread(target=attempt, args=("W2", second)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


def test_two_connections_claim_one_run_with_one_winner(db_path: str) -> None:
    # Sample: Two stores claim run N of 200 at once. One gets generation 1. The other gets none.
    first, second = SqliteStore(db_path), SqliteStore(db_path)
    try:
        for index in range(200):
            revision = f"rev-{index}"
            make_run(first, key=f"trade-{index}", revision=revision)
            results = race(first, second, revision)
            won = [claim for claim in results.values() if claim is not None]
            assert len(results) == 2 and len(won) == 1, (index, results)
            assert won[0].run.generation == 1
    finally:
        first.close()
        second.close()


def _raw(db_path: str) -> sqlite3.Connection:
    return sqlite3.connect(db_path, isolation_level=None)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE events SET body = '{}' WHERE seq = 1",
        "DELETE FROM events WHERE seq = 1",
    ],
)
def test_events_refuse_update_and_delete(db_path: str, statement: str) -> None:
    # Sample: Make R-TRADE-0042 with event 1. Run a raw UPDATE or DELETE on events. Get an abort.
    store = SqliteStore(db_path)
    try:
        make_run(store)
        conn = _raw(db_path)
        try:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(statement)
            assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        store.close()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE checkpoints SET blob_digest = NULL WHERE seq = 1",
        "DELETE FROM checkpoints WHERE seq = 1",
    ],
)
def test_checkpoints_refuse_update_and_delete(db_path: str, statement: str) -> None:
    # Sample: Add checkpoint row 1 to R-TRADE-0042. Run a raw UPDATE or DELETE. Get an abort.
    store = SqliteStore(db_path)
    try:
        run_id = make_run(store)
        conn = _raw(db_path)
        try:
            conn.execute(
                "INSERT INTO checkpoints VALUES (?, 1, 'a', 'b', NULL, NULL, 'c', 'd', 'e')",
                (run_id,),
            )
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(statement)
            assert conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        store.close()


def test_call_after_close_gives_store_unavailable(db_path: str) -> None:
    # Sample: Close the store. Call get_run for R-TRADE-0042. Get STORE_UNAVAILABLE.
    store = SqliteStore(db_path)
    run_id = make_run(store)
    store.close()
    with pytest.raises(AgencoveryError) as caught:
        store.get_run(TENANT, run_id)
    assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
    with pytest.raises(AgencoveryError) as health:
        store.health()
    assert health.value.code == ErrorCode.STORE_UNAVAILABLE


def test_list_run_ids_filters_by_tenant(tmp_path: Path) -> None:
    # Sample: Store one run for T-ACME and one for T-BETA. Ask for T-BETA. Get one pair.
    store = SqliteStore(str(tmp_path / "agc.db"))
    for tenant, key in (("T-ACME", "trade-0042"), ("T-BETA", "trade-0043")):
        store.create_run(
            tenant=tenant,
            request_key=key,
            spec_digest=digest_of("S-TRADE-CASH"),
            pins={"model": "m-1"},
            code_revision="rev-a1",
            max_micro_usd=100_000,
            requester="U-ANA",
            principal="agent-trade",
        )
    assert len(store.list_run_ids()) == 2
    only = store.list_run_ids("T-BETA")
    assert [t for t, _ in only] == ["T-BETA"]
