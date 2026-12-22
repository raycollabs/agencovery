from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agencovery.engine.recovery import recover
from agencovery.engine.sweep import BlobEntry, sweep
from agencovery.model import AgencoveryError, ErrorCode, RunState, digest_of
from agencovery.store.memory import MemoryStore
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

REV = "rev-r1"


def _make_store(backend: str, tmp_path: Path, clock: FileClock) -> Any:
    if backend == "memory":
        return MemoryStore(clock)
    return SqliteStore(str(tmp_path / "r1.db"), clock)


def _create(store: Any, tenant: str, key: str) -> str:
    return store.create_run(
        tenant=tenant,
        request_key=key,
        spec_digest=digest_of({"k": key}),
        pins={},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="req",
        principal="prin",
    )


class FakeBlobs:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def put(self, data: bytes) -> str:
        return digest_of(data.decode())

    def get(self, digest: str) -> bytes:
        raise AgencoveryError(ErrorCode.BLOB_NOT_FOUND, digest)

    def exists(self, digest: str) -> bool:
        return True

    def delete(self, digest: str, actor: str, reason: str) -> None:
        self.deleted.append(digest)


class G1R1Tests:
    @pytest.mark.parametrize("backend", ["memory", "sqlite"])
    def test_tenant_claim(self, backend: str, tmp_path: Path) -> None:
        # Sample: Queue B1 first and A1 second at revision V1. Claim for A. Check A1 and unchanged
        # B1.
        clock = FileClock(tmp_path / "clock")
        store = _make_store(backend, tmp_path, clock)
        try:
            b1 = _create(store, "T-BETA", "B1")
            clock.advance(1)
            a1 = _create(store, "T-ACME", "A1")

            got = store.claim(tenant="T-ACME", worker="W-A", code_revisions=[REV])
            assert got is not None
            assert got.run.run_id == a1
            assert got.run.tenant == "T-ACME"

            b_view = store.get_run(b1, tenant="T-BETA")
            assert b_view.state is RunState.PENDING
            assert b_view.generation == 0
            assert store.read_events(b1, tenant="T-BETA")[-1].kind == "RUN_CREATED"
        finally:
            if hasattr(store, "close"):
                store.close()

    @pytest.mark.parametrize("backend", ["memory", "sqlite"])
    def test_foreign_only(self, backend: str, tmp_path: Path) -> None:
        # Sample: Queue B1 only. Recover for A. Check no result and unchanged B1 generation and
        # audit count.
        clock = FileClock(tmp_path / "clock")
        store = _make_store(backend, tmp_path, clock)
        try:
            b1 = _create(store, "T-BETA", "B1")
            events_before = len(store.read_events(b1, tenant="T-BETA"))

            res = recover(store, tenant="T-ACME", worker="W-A", code_revisions=[REV])
            assert res is None

            b_view = store.get_run(b1, tenant="T-BETA")
            assert b_view.generation == 0
            assert b_view.state is RunState.PENDING
            assert len(store.read_events(b1, tenant="T-BETA")) == events_before
        finally:
            if hasattr(store, "close"):
                store.close()

    @pytest.mark.parametrize("backend", ["memory", "sqlite"])
    def test_scope_required(self, backend: str, tmp_path: Path) -> None:
        # Sample: Omit tenant on worker admission. Check refusal before storage access.
        clock = FileClock(tmp_path / "clock")
        store = _make_store(backend, tmp_path, clock)
        try:
            _create(store, "T-ACME", "A1")
            for bad in ("", "   "):
                with pytest.raises(AgencoveryError) as exc:
                    store.claim(tenant=bad, worker="W-A", code_revisions=[REV])
                assert exc.value.code is ErrorCode.TENANT_SCOPE_REQUIRED
                with pytest.raises(AgencoveryError) as exc2:
                    recover(store, tenant=bad, worker="W-A", code_revisions=[REV])
                assert exc2.value.code is ErrorCode.TENANT_SCOPE_REQUIRED

            # Mismatched return from a buggy store must fail closed.
            class BadStore:
                def claim(self, **kwargs: Any) -> Any:
                    return store.claim(
                        tenant="T-BETA",
                        worker=kwargs["worker"],
                        code_revisions=kwargs["code_revisions"],
                    )

            _create(store, "T-BETA", "B1")
            with pytest.raises(AgencoveryError) as exc3:
                recover(BadStore(), tenant="T-ACME", worker="W-A", code_revisions=[REV])  # type: ignore[arg-type]
            assert exc3.value.code is ErrorCode.TENANT_MISMATCH
        finally:
            if hasattr(store, "close"):
                store.close()

    @pytest.mark.parametrize("backend", ["memory", "sqlite"])
    def test_maintenance_scope(self, backend: str, tmp_path: Path) -> None:
        # Sample: Expire B1 and sweep as A. Check no change to B1 or its blob.
        clock = FileClock(tmp_path / "clock")
        store = _make_store(backend, tmp_path, clock)
        try:
            b1 = _create(store, "T-BETA", "B1")
            a1 = _create(store, "T-ACME", "A1")
            store.claim(tenant="T-BETA", worker="W-B", code_revisions=[REV], lease_seconds=10)
            store.claim(tenant="T-ACME", worker="W-A", code_revisions=[REV], lease_seconds=10)
            clock.advance(20)

            with pytest.raises(AgencoveryError) as exc:
                sweep(store, now=clock())
            assert exc.value.code is ErrorCode.TENANT_SCOPE_REQUIRED

            blobs = FakeBlobs()
            old = clock() - timedelta(hours=5)
            rep = sweep(
                store,
                now=clock(),
                tenant="T-ACME",
                runs=[("T-ACME", a1)],
                blobs=blobs,
                candidates=[BlobEntry(digest_of({"blob": "shared"}), old)],
                complete=True,
            )
            assert rep.expired_runs == [a1]
            assert rep.deleted_blobs == []
            assert rep.kept_blobs == 1
            assert blobs.deleted == []
            assert store.get_run(b1, tenant="T-BETA").state is RunState.RUNNING

            # Explicit global maintenance with complete listing may delete orphan blobs.
            rep_global = sweep(
                store,
                now=clock(),
                global_maintenance=True,
                runs=[("T-ACME", a1), ("T-BETA", b1)],
                blobs=blobs,
                candidates=[BlobEntry(digest_of({"blob": "shared"}), old)],
                complete=True,
            )
            assert rep_global.expired_runs == [b1]
            assert len(rep_global.deleted_blobs) == 1
        finally:
            if hasattr(store, "close"):
                store.close()
