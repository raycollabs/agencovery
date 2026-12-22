from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from engine_support import REQUESTER, TENANT, Clock, Env

from agencovery.engine.sweep import sweep
from agencovery.model import (
    AgencoveryError,
    EffectClass,
    ErrorCode,
    RecoveryPolicy,
    Reservation,
    digest_of,
)
from agencovery.testing.fakes import FakeBlobStore, FakeSnapshotter
from agencovery.testing.tamper import TamperMemoryStore, TamperSqliteStore

KINDS = ("memory", "sqlite")


def build(kind: str, folder: Path) -> Env:
    # Sample: Build run R-TRADE-0042 of T-ACME on a store with hooks. Use a clock at 10:00:00.
    clock = Clock()
    store: Any
    if kind == "sqlite":
        store = TamperSqliteStore(str(folder / "agc.db"), clock=clock)
    else:
        store = TamperMemoryStore(clock=clock)
    run_id = store.create_run(
        tenant=TENANT,
        request_key="B-77",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision="rev-a1",
        max_micro_usd=100_000,
        requester=REQUESTER,
        principal="agent-trade",
        recovery_policy=RecoveryPolicy.ON,
        max_resumes=3,
    )
    return Env(store, clock, run_id)


@pytest.fixture(params=KINDS)
def env(request: pytest.FixtureRequest, tmp_path: Path) -> Env:
    return build(request.param, tmp_path)


class TestFakeBlobStore:
    def test_put_get_exists_delete_keep_an_audit_row(self) -> None:
        # Sample: Put b"tar of C1". Get it. Delete it as agencovery-sweep. The audit has 1 row.
        blobs = FakeBlobStore()
        digest = blobs.put(b"tar of C1")
        assert blobs.get(digest) == b"tar of C1" and blobs.exists(digest)
        blobs.delete(digest, "agencovery-sweep", "orphan blob")
        assert not blobs.exists(digest)
        assert blobs.audit == [(digest, "agencovery-sweep", "orphan blob")]

    def test_missing_blob_raises_blob_not_found(self) -> None:
        # Sample: Get digest D9 that was never stored. Raise BLOB_NOT_FOUND. Delete it. Raise too.
        blobs = FakeBlobStore()
        with pytest.raises(AgencoveryError) as caught:
            blobs.get("9" * 64)
        assert caught.value.code == ErrorCode.BLOB_NOT_FOUND
        with pytest.raises(AgencoveryError):
            blobs.delete("9" * 64, "agencovery-sweep", "orphan blob")


class TestFakeSnapshotter:
    def test_save_then_restore_gives_equal_digests(self, tmp_path: Path) -> None:
        # Sample: Save booking.md of lot 1. Restore it to a new folder. Both digests are equal.
        old, new = tmp_path / "old", tmp_path / "new"
        old.mkdir()
        new.mkdir()
        (old / "booking.md").write_text("B-77 lot-1 100 shares ACME")
        snapshotter = FakeSnapshotter(FakeBlobStore())
        blob, digest = snapshotter.save(old)
        assert snapshotter.restore(blob, new) == digest
        assert (new / "booking.md").read_text() == "B-77 lot-1 100 shares ACME"
        assert snapshotter.saved == 1

    def test_failure_switches_give_a_missing_blob_and_a_wrong_digest(self, tmp_path: Path) -> None:
        # Sample: Set fail_with SNAPSHOT_MISSING. Restore raises it. Set wrong_digest. Get zeros.
        (tmp_path / "booking.md").write_text("B-77 lot-1 100 shares ACME")
        snapshotter = FakeSnapshotter(FakeBlobStore())
        blob, _ = snapshotter.save(tmp_path)
        snapshotter.wrong_digest = True
        assert snapshotter.restore(blob, tmp_path / "t1") == "0" * 64
        snapshotter.fail_with = ErrorCode.SNAPSHOT_MISSING
        with pytest.raises(AgencoveryError) as caught:
            snapshotter.restore(blob, tmp_path / "t2")
        assert caught.value.code == ErrorCode.SNAPSHOT_MISSING


class TestTamperHooks:
    def test_changed_effect_row_shows_in_the_sweep_report(self, env: Env) -> None:
        # Sample: Set the charge of lot-1 to 7 with the hook. The sweep reports the field.
        env.claim()
        key = env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        env.receipt(key)
        env.store.change_effect(env.run_id, key, 1, charged_micro_usd=7)  # type: ignore[attr-defined]
        rows = env.store.read_effects(env.run_id, tenant=TENANT)
        assert rows[0].charged_micro_usd == 7
        report = sweep(env.store, now=env.clock(), tenant=TENANT, runs=[(TENANT, env.run_id)])
        assert report.projection_mismatches == [f"{env.run_id}:{key}:1:charged_micro_usd"]

    def test_changed_reservation_is_written_as_text(self, env: Env) -> None:
        # Sample: Set the reservation of lot-1 to RELEASED with the hook. read_effects shows it.
        env.claim()
        key = env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT, reserve=40_000)
        env.store.change_effect(  # type: ignore[attr-defined]
            env.run_id, key, 1, reservation=Reservation.RELEASED
        )
        assert env.store.read_effects(env.run_id, tenant=TENANT)[0].reservation == (
            Reservation.RELEASED
        )

    def test_changed_payload_is_read_back(self, env: Env) -> None:
        # Sample: Put 24 bytes for T-ACME. Change them with the hook. Read the new bytes.
        digest = env.store.put_payload(tenant=TENANT, data=b'{"order":"B-77","lot":1}')
        env.store.change_payload(TENANT, digest, b"changed")  # type: ignore[attr-defined]
        assert env.store.get_payload(digest, tenant=TENANT) == b"changed"

    def test_cleared_payloads_raise_not_found(self, env: Env) -> None:
        # Sample: Put 24 bytes. Clear all payloads with the hook. get_payload raises NOT_FOUND.
        digest = env.store.put_payload(tenant=TENANT, data=b'{"order":"B-77","lot":1}')
        env.store.clear_payloads()  # type: ignore[attr-defined]
        with pytest.raises(AgencoveryError) as caught:
            env.store.get_payload(digest, tenant=TENANT)
        assert caught.value.code == ErrorCode.NOT_FOUND

    def test_changed_event_body_breaks_the_chain(self, env: Env) -> None:
        # Sample: Change the body of event 3 with the hook. verify_chain raises CHAIN_BROKEN.
        env.claim()
        env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        env.store.verify_chain(env.run_id, tenant=TENANT)
        env.store.change_event_body(env.run_id, 3, {"reserve_micro_usd": 9})  # type: ignore[attr-defined]
        with pytest.raises(AgencoveryError) as caught:
            env.store.verify_chain(env.run_id, tenant=TENANT)
        assert caught.value.code == ErrorCode.CHAIN_BROKEN

    def test_event_triggers_stay_in_force_after_the_sqlite_hook(self, tmp_path: Path) -> None:
        # Sample: Use the event hook two times on SQLite. A plain UPDATE on events still fails.
        env = build("sqlite", tmp_path)
        env.claim()
        env.store.change_event_body(env.run_id, 2, {"a": 1})  # type: ignore[attr-defined]
        env.store.change_event_body(env.run_id, 2, {"a": 2})  # type: ignore[attr-defined]
        with pytest.raises(sqlite3.DatabaseError):
            env.store._conn.execute("UPDATE events SET v = 2")  # type: ignore[attr-defined]
