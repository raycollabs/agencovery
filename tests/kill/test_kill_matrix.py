from __future__ import annotations

import csv
import json
import multiprocessing
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bench.kill_matrix import (
    HITS,
    POINTS,
    SUPERSEDE_SEED,
    ZOMBIES,
    Case,
    kill_process,
    note,
    plan_case,
    run_case,
    run_matrix,
    run_zombie,
    stop_process,
)
from bench.kill_polaris import check_run
from helpers import wait_at_point, wait_for_marker

from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock
from agencovery.testing.remote import StoreHost, connect

QUICK_SEEDS = 50
STORES = ("memory", "sqlite")


def run_one(case: Case, root: Path) -> dict[str, Any]:
    # Sample: Run one case on its own folder. A memory case gets its own host.
    if case.store == "memory":
        with StoreHost() as host:
            return run_case(case, root, host)
    return run_case(case, root, None)


class KillHarnessTests:
    def test_quick_kill_matrix_passes_on_memory_and_sqlite(self, tmp_path: Path) -> None:
        # Sample: Run 50 seeded kills on memory and sqlite. Each run ends SUCCEEDED or NEEDS_REVIEW.
        summary = run_matrix(QUICK_SEEDS, STORES, tmp_path, commit="test")
        assert summary["failures"] == []
        assert summary["runs"] == 2 * (QUICK_SEEDS + 3)
        assert set(summary["counts"]) <= {"SUCCEEDED", "NEEDS_REVIEW"}
        assert summary["killed"] >= 2 * 40
        # Sample: Each store has 5 kills at AFTER_INTENT. A point with 0 kills fails the test.
        for store in STORES:
            for point in POINTS:
                if point != "TIME":
                    assert summary["kills_by_point"][store].get(point, 0) >= 1, (store, point)
        assert multiprocessing.active_children() == []

    def test_quick_kill_matrix_writes_csv_and_json(self, tmp_path: Path) -> None:
        # Sample: Run 10 seeds on sqlite. The CSV has 13 rows of 6 columns. The JSON has the commit.
        run_matrix(10, ("sqlite",), tmp_path, commit="abc1234")
        with (tmp_path / "kill_matrix.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 13
        assert list(rows[0]) == [
            "seed",
            "store",
            "fault_point",
            "end_state",
            "broker_count",
            "resume_seconds",
        ]
        assert {r["fault_point"] for r in rows} >= set(POINTS)
        body = json.loads((tmp_path / "kill_matrix.json").read_text(encoding="utf-8"))
        assert body["commit"] == "abc1234" and body["failures"] == []
        assert list(tmp_path.glob("agc-kill-*")) == []

    @pytest.mark.postgres
    def test_quick_kill_matrix_passes_on_postgres(self, tmp_path: Path) -> None:
        # Sample: Run 50 seeded kills on PostgreSQL. Each run ends SUCCEEDED or NEEDS_REVIEW.
        if not os.environ.get("AGENCOVERY_TEST_PG_DSN"):
            pytest.skip("set AGENCOVERY_TEST_PG_DSN")
        summary = run_matrix(QUICK_SEEDS, ("postgres",), tmp_path, commit="test")
        assert summary["failures"] == []
        assert summary["runs"] == QUICK_SEEDS + 3
        assert set(summary["counts"]) <= {"SUCCEEDED", "NEEDS_REVIEW"}
        assert multiprocessing.active_children() == []

    @pytest.mark.slow
    def test_full_kill_matrix_passes(self, tmp_path: Path) -> None:
        # Sample: Run 1,000 seeded kills on memory and sqlite. Get no failure.
        summary = run_matrix(1000, STORES, tmp_path, commit="nightly", jobs=6)
        assert summary["failures"] == []

    def test_real_kill_ends_a_child_at_the_fault_point(self, tmp_path: Path) -> None:
        # Sample: A child reaches AFTER_RECEIPT. The parent kills it. The exit code is not 0.
        context = multiprocessing.get_context("spawn")
        process = context.Process(target=wait_at_point, args=(str(tmp_path),))
        process.start()
        assert wait_for_marker(tmp_path)
        assert (tmp_path / "marker").read_text() == "AFTER_RECEIPT"
        assert process.is_alive()
        kill_process(process)
        assert not process.is_alive()
        assert process.exitcode not in (0, None)

    def test_harness_refuses_to_start_with_a_provider_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: Set DEEPSEEK_API_KEY to a fake value. The matrix raises. No folder is made.
        monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-value")
        with pytest.raises(RuntimeError):
            run_matrix(1, ("sqlite",), tmp_path, commit="x")
        assert list(tmp_path.iterdir()) == []

    def test_plan_is_repeatable_and_covers_all_points(self) -> None:
        # Sample: Plan seeds 0 to 49 two times. Both plans are equal. All 9 points and TIME appear.
        first = [plan_case(seed, "sqlite") for seed in range(QUICK_SEEDS)]
        assert first == [plan_case(seed, "sqlite") for seed in range(QUICK_SEEDS)]
        assert {c.point for c in first} == set(POINTS)
        assert len(HITS) == 9
        assert {c.mode for c in first} == {"idem", "unsafe_probe", "unsafe_noprobe"}


class KillCaseTests:
    @pytest.mark.parametrize("store", STORES)
    def test_unsafe_write_without_probe_needs_review(self, store: str, tmp_path: Path) -> None:
        # Sample: Kill W1 after the broker books lot-1, before the receipt. No probe. NEEDS_REVIEW.
        case = Case(1, store, "AFTER_EFFECT_BEFORE_RECEIPT", 2, "unsafe_noprobe")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        assert row["end_state"] == "NEEDS_REVIEW" and row["broker_count"] == 1
        assert row["lease"] > 0 and row["generation"] >= 2
        assert row["db_time"].endswith("Z") and row["deadline"].endswith("Z")

    @pytest.mark.parametrize("store", STORES)
    def test_unsafe_write_with_probe_books_each_lot_once(self, store: str, tmp_path: Path) -> None:
        # Sample: Kill W1 after the broker books lot-1. The probe finds it. 2 bookings in all.
        case = Case(2, store, "AFTER_EFFECT_BEFORE_RECEIPT", 2, "unsafe_probe")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        assert row["end_state"] == "SUCCEEDED" and row["broker_count"] == 2

    @pytest.mark.parametrize("store", STORES)
    def test_idempotent_write_retries_with_the_same_key(self, store: str, tmp_path: Path) -> None:
        # Sample: Kill W1 after the intent of lot-2. W2 retries with the same key. 2 bookings.
        case = Case(3, store, "AFTER_INTENT", 5, "idem")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        assert row["end_state"] == "SUCCEEDED" and row["broker_count"] == 2

    @pytest.mark.parametrize("store", STORES)
    def test_kill_in_restore_then_third_worker_finishes(self, store: str, tmp_path: Path) -> None:
        # Sample: Kill W1 after checkpoint 1. Kill W2 in the restore. W3 finishes. 2 bookings.
        case = Case(4, store, "DURING_RESTORE", 0, "idem")
        row = run_one(case, tmp_path)
        assert row["failures"] == [] and row["killed"]
        assert row["end_state"] == "SUCCEEDED" and row["broker_count"] == 2

    @pytest.mark.parametrize("store", STORES)
    def test_supersede_kill_recover_at_new_generation_books_once(
        self, store: str, tmp_path: Path
    ) -> None:
        # Sample: Rule DR-7 changes. W2 supersedes and dies after its receipt. W3 gets a memo hit.
        case = Case(SUPERSEDE_SEED, store, "SUPERSEDE", 0, "idem", "supersede")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        assert row["end_state"] == "SUCCEEDED" and row["broker_count"] == 2


class ZombieTests:
    @pytest.mark.parametrize("store", STORES)
    def test_stale_worker_is_fenced_after_a_booking_when_released(
        self, store: str, tmp_path: Path
    ) -> None:
        # Sample: W1 books lot-2 and stops alive. W2 idles, then takes over. W1 is then refused.
        case = Case(9002, store, *ZOMBIES[9002])
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        assert row["end_state"] == "SUCCEEDED" and row["broker_count"] == 2

    @pytest.mark.parametrize("store", STORES)
    def test_stale_worker_makes_no_booking_when_released_before_its_intent(
        self, store: str, tmp_path: Path
    ) -> None:
        # Sample: W1 stops alive before the intent of lot-2. W2 books it. W1 goes on. 2 bookings.
        case = Case(9003, store, *ZOMBIES[9003])
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        assert row["end_state"] == "SUCCEEDED" and row["broker_count"] == 2


class KillPolarisTests:
    def test_polaris_detects_two_bookings_for_one_key(self, tmp_path: Path) -> None:
        # Sample: After a good run, add a second row for key lot-1. The polaris reports polaris3.
        case = Case(5, "sqlite", "AFTER_RECEIPT", 3, "unsafe_probe")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        folder = tmp_path / "sqlite-5"
        con = sqlite3.connect(folder / "broker.db")
        key = con.execute("SELECT idempotency_key FROM booking LIMIT 1").fetchone()[0]
        con.execute(
            "INSERT INTO booking (idempotency_key, lot, shares, tenant) "
            "VALUES (?, 'lot-1', 100, 'T-ACME')",
            (key,),
        )
        con.commit()
        con.close()
        failures = check_with(folder, "unsafe_probe", tmp_path)
        assert any(f.startswith("polaris3") for f in failures)

    def test_polaris_detects_a_wrong_workspace(self, tmp_path: Path) -> None:
        # Sample: After a good run, change booking.md. The polaris reports polaris7.
        case = Case(6, "sqlite", "AFTER_CHECKPOINT", 0, "idem")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        folder = tmp_path / "sqlite-6"
        workspace = max(folder.glob("ws-W*"), key=lambda p: p.name)
        (workspace / "booking.md").write_bytes(b"B-77 lot-1 100 shares ACME\n")
        failures = check_with(folder, "idem", tmp_path, workspace)
        assert any(f.startswith("polaris7") for f in failures)

    def test_polaris_sweep_removes_an_orphan_blob(self, tmp_path: Path) -> None:
        # Sample: Put blob D9 with no checkpoint. The polaris sweep deletes it. No polaris8 failure.
        from agencovery.blob.filesystem import FilesystemBlobStore

        case = Case(7, "sqlite", "DURING_SNAPSHOT_SAVE", 0, "idem")
        row = run_one(case, tmp_path)
        assert row["failures"] == []
        folder = tmp_path / "sqlite-7"
        orphan = FilesystemBlobStore(folder / "blobs").put(b"D9 orphan")
        assert check_with(folder, "idem", tmp_path) == []
        assert not FilesystemBlobStore(folder / "blobs").exists(orphan)


def check_with(folder: Path, mode: str, root: Path, workspace: Path | None = None) -> list[str]:
    # Sample: Open the SQLite file after the run. Run the 8 polaris checks. Get the failure list.
    clock = FileClock(folder / "clock.txt")
    store = SqliteStore(str(folder / "agc.db"), clock=clock)
    try:
        run_id = store_run_id(folder)
        final = workspace or max(folder.glob("ws-W*"), key=lambda p: p.name)
        return check_run(
            store,
            run_id=run_id,
            broker_path=str(folder / "broker.db"),
            blob_dir=str(folder / "blobs"),
            workspace=final,
            mode=mode,
            now=clock(),
        )
    finally:
        store.close()


def store_run_id(folder: Path) -> str:
    # Sample: Read the run ID of the only run in agc.db. Get R-<hex>.
    con = sqlite3.connect(folder / "agc.db")
    try:
        return str(con.execute("SELECT run_id FROM runs").fetchone()[0])
    finally:
        con.close()


def test_kills_by_point_counts_plain_cases_only(tmp_path: Path) -> None:
    # Sample: Run 10 seeds on sqlite. The zombie cases add no count to kills_by_point.
    summary = run_matrix(10, ("sqlite",), tmp_path, commit="abc1234")
    plain = sum(summary["kills_by_point"]["sqlite"].values())
    assert plain <= summary["killed"] - 2


class TestKillConfirm:
    def test_kill_fails_when_child_survives_denied_stop(self, tmp_path: Path) -> None:
        # Sample: The stop is denied. The child stays alive. The result names the pid. Then stop it.
        context = multiprocessing.get_context("spawn")
        process = context.Process(target=wait_at_point, args=(str(tmp_path),))
        process.start()
        assert wait_for_marker(tmp_path)

        def denied(_process: Any) -> None:
            raise PermissionError("access denied")

        try:
            problem = kill_process(process, stop=denied)
            assert problem is not None and f"pid {process.pid}" in problem
            assert "still alive" in problem
        finally:
            stop_process(process)
            process.join(30)

    def test_kill_passes_when_the_stop_works(self, tmp_path: Path) -> None:
        # Sample: A child waits at the fault point. The stop works. The result is None.
        context = multiprocessing.get_context("spawn")
        process = context.Process(target=wait_at_point, args=(str(tmp_path),))
        process.start()
        assert wait_for_marker(tmp_path)
        assert kill_process(process) is None
        assert note(None) == ""


def child(exitcode: int | None, alive: bool = False) -> Any:
    # Sample: A child exits with code 1 and is not alive. Join returns at once.
    return SimpleNamespace(
        exitcode=exitcode, pid=4242, join=lambda _timeout=None: None, is_alive=lambda: alive
    )


class TestZombieCheck:
    def test_worker_error_is_not_reported_as_a_valid_lease_claim(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: W2 exits 1 with "OperationalError: too many clients". The result names that error.
        import bench.kill_matrix as module

        children = iter([child(None, alive=True), child(1), child(0)])
        monkeypatch.setattr(module, "spawn", lambda cfg: next(children))
        monkeypatch.setattr(module, "stage_wait", lambda *args: "reached")
        trace = "Traceback\npsycopg.OperationalError: too many clients"
        (tmp_path / "W2.error").write_text(json.dumps({"trace": trace}), encoding="utf-8")
        errors, _, _ = run_zombie({}, tmp_path, FileClock(tmp_path / "clock.txt"), [{}, {}])
        assert any("worker error" in text and "too many clients" in text for text in errors)
        assert not any("valid lease" in text for text in errors)


class TestPostgresKillWait:
    def test_wait_pg_unlocked_polls_until_clear(self) -> None:
        # Sample: Two polls see a lock and the third clears. Wait returns True.
        from bench.kill_matrix import wait_pg_unlocked

        replies = iter([{"?column?": 1}, {"?column?": 1}, None])
        fake = SimpleNamespace(_run=lambda fn: fn(SimpleNamespace(one=lambda *_a: next(replies))))
        assert wait_pg_unlocked(fake, "agc_test", timeout=1.0) is True
        stuck = SimpleNamespace(_run=lambda fn: fn(SimpleNamespace(one=lambda *_a: {"col": 1})))
        assert wait_pg_unlocked(stuck, "agc_test", timeout=0.02) is False

    @pytest.mark.postgres
    def test_wait_pg_unlocked_waits_for_killed_backend_lock(self) -> None:
        # Sample: Killed worker leaves an active backend query lock. Wait clears before claim.
        dsn = os.environ.get("AGENCOVERY_TEST_PG_DSN")
        if not dsn:
            pytest.skip("set AGENCOVERY_TEST_PG_DSN")
        import subprocess
        import sys
        import time

        import psycopg
        from bench.kill_matrix import wait_pg_unlocked

        from agencovery.model import RecoveryPolicy, digest_of
        from agencovery.store.postgres import PostgresStore

        schema = f"agc_wait_{os.getpid()}"
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            admin.execute(f"CREATE SCHEMA {schema}")
        shift = 0.0
        store = PostgresStore(dsn, schema=schema, clock_shift=lambda: shift)
        child_proc: subprocess.Popen[str] | None = None
        script = (
            "import sys, psycopg\n"
            "dsn, sch, rid = sys.argv[1:4]\n"
            "conn = psycopg.connect(dsn, options=f'-c search_path={sch}')\n"
            "conn.execute('UPDATE agc_runs SET owner = %s WHERE run_id = %s', ('W1', rid))\n"
            "print('LOCKED', flush=True)\n"
            "conn.execute('SELECT pg_sleep(0.3)')\n"
            "conn.commit()\n"
        )
        try:
            run_id = store.create_run(
                tenant="T-ACME",
                request_key="rk-wait",
                spec_digest=digest_of("spec"),
                pins={"m": "x"},
                code_revision="rev1",
                max_micro_usd=100,
                requester="u",
                principal="p",
                recovery_policy=RecoveryPolicy.ON,
                max_resumes=6,
            )
            assert (
                store.claim(tenant="T-ACME", worker="W1", code_revisions=["rev1"], lease_seconds=30)
                is not None
            )
            child_proc = subprocess.Popen(  # noqa: S603
                [sys.executable, "-c", script, dsn, schema, run_id],
                stdout=subprocess.PIPE,
                text=True,
            )
            assert child_proc.stdout is not None
            assert child_proc.stdout.readline().strip() == "LOCKED"
            time.sleep(0.05)
            child_proc.kill()
            child_proc.wait(timeout=10)
            shift = 31.0
            assert wait_pg_unlocked(store, schema, timeout=5.0) is True
            reclaimed = store.claim(
                tenant="T-ACME", worker="W2", code_revisions=["rev1"], lease_seconds=30
            )
            assert reclaimed is not None and reclaimed.run.generation == 2
        finally:
            if child_proc is not None and child_proc.poll() is None:
                child_proc.kill()
                child_proc.wait(timeout=5)
            store.close()
            with psycopg.connect(dsn, autocommit=True) as admin:
                admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")

    def test_late_heartbeat_of_a_killed_worker_delays_the_recovery(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: Kill W1. Its last heartbeat crosses a clock jump of 31 s. W2 is idle.
        # Sample: The lease ends. W3 recovers the run. The run ends SUCCEEDED with 2 bookings.
        advance = FileClock.advance
        late: list[int] = []
        runs: list[str] = []
        with StoreHost() as host:
            store = connect(host.address, "memory-19", host.authkey)

            def open_store(store_id: str, clock_path: str) -> Any:
                store.open_remote(clock_path)
                create = store.create_run
                store.create_run = lambda **kw: runs.append(create(**kw)) or runs[0]
                return store

            def heartbeat_then_advance(clock: FileClock, seconds: int) -> None:
                if not late:
                    late.append(1)
                    held = store.get_run(runs[0], tenant="T-ACME").generation
                    store.heartbeat(runs[0], held, tenant="T-ACME", lease_seconds=seconds + 30)
                advance(clock, seconds)

            monkeypatch.setattr(FileClock, "advance", heartbeat_then_advance)
            shared = SimpleNamespace(address=host.address, authkey=host.authkey, open=open_store)
            row = run_case(Case(19, "memory", "AFTER_RECEIPT", 2, "idem"), tmp_path, shared)
        assert late == [1]
        assert row["failures"] == []
        assert (row["end_state"], row["broker_count"]) == ("SUCCEEDED", 2)
