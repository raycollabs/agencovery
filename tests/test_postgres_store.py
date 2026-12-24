from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import pytest

from agencovery.model import TRANSITIONS, AgencoveryError, ErrorCode, RunState, digest_of
from agencovery.store.postgres.migrate import load_migrations

psycopg = pytest.importorskip("psycopg", reason="psycopg is not installed (extra postgres)")

from agencovery.store.postgres import PostgresStore  # noqa: E402
from postgres_harness import DSN_VARIABLE, pg_dsn, require_server  # noqa: E402

CODE = "rev-a1"
TENANT = "T-ACME"
SPEC = digest_of({"spec": "trade-0042"})
_numbers = itertools.count(1)


@dataclass
class Db:
    dsn: str
    schema: str
    admin: Any
    store: PostgresStore


def make_run(store: PostgresStore, key: str = "trade-0042", tenant: str = TENANT) -> str:
    return store.create_run(
        tenant=tenant,
        request_key=key,
        spec_digest=SPEC,
        pins={"model": "scripted-1"},
        code_revision=CODE,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="A-BOOKER",
    )


@pytest.fixture
def db() -> Iterator[Db]:
    dsn = pg_dsn()
    if dsn is None:
        pytest.skip(f"set {DSN_VARIABLE} to run the PostgreSQL tests")
    schema = f"agc_s{next(_numbers)}_{threading.get_native_id()}"
    require_server(dsn)
    admin = psycopg.connect(dsn, autocommit=True)
    admin.execute(f"CREATE SCHEMA {schema}")
    admin.execute(f"SET search_path = {schema}")
    store = PostgresStore(dsn, schema=schema)
    yield Db(dsn, schema, admin, store)
    store.close()
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.close()


def sqlstate_of(db: Db, sql: str, params: tuple[Any, ...] = ()) -> str | None:
    # Sample: Run UPDATE on agc_events. Get "AGC01". Run SELECT 1. Get None.
    try:
        db.admin.execute(sql, params)
    except psycopg.Error as error:
        return str(error.sqlstate)
    return None


@pytest.mark.postgres
class TestPostgresGuards:
    def test_event_update_and_delete_refused(self, db: Db) -> None:
        # Sample: Create R1 with 1 event. UPDATE and DELETE it. Get AGC01 twice. 1 event stays.
        run_id = make_run(db.store)
        assert sqlstate_of(db, "UPDATE agc_events SET kind = 'NOTE'") == "AGC01"
        assert sqlstate_of(db, "DELETE FROM agc_events WHERE run_id = %s", (run_id,)) == "AGC01"
        assert sqlstate_of(db, "TRUNCATE agc_events") == "AGC01"
        assert len(db.store.read_events(run_id, tenant=TENANT)) == 1

    def test_event_outside_the_chain_refused(self, db: Db) -> None:
        # Sample: Insert event 5 for a run with 1 event. Get AGC01.
        run_id = make_run(db.store)
        sql = (
            "INSERT INTO agc_events (run_id, seq, v, generation, kind, at, body_text, "
            "prev_digest, digest) VALUES (%s, 5, 1, 0, 'NOTE', 'x', '{}', %s, %s)"
        )
        assert sqlstate_of(db, sql, (run_id, "a" * 64, "b" * 64)) == "AGC01"

    def test_run_identity_columns_refused(self, db: Db) -> None:
        # Sample: Change the tenant of R1 to T-OTHER. Get AGC01. Change last_seq upward. Pass.
        run_id = make_run(db.store)
        assert sqlstate_of(db, "UPDATE agc_runs SET tenant = 'T-OTHER'") == "AGC01"
        assert sqlstate_of(db, "UPDATE agc_runs SET last_seq = 0") == "AGC01"
        assert sqlstate_of(db, "DELETE FROM agc_runs WHERE run_id = %s", (run_id,)) == "AGC01"

    def test_transition_table_equals_model(self, db: Db) -> None:
        # Sample: Ask agc_transition_ok for 64 state pairs. Get the same answer as the model.
        for old, new in itertools.product(RunState, RunState):
            row = db.admin.execute("SELECT agc_transition_ok(%s, %s)", (old.value, new.value))
            expected = new in TRANSITIONS[old]
            got = row.fetchone()
            assert got is not None
            assert got[0] == expected, (old, new)

    def test_ended_run_refuses_state_change(self, db: Db) -> None:
        # Sample: Cancel a PENDING run. UPDATE its state to RUNNING. Get AGC01.
        run_id = make_run(db.store)
        db.store.request_cancel(run_id, tenant=TENANT, actor="U-ANA")
        assert sqlstate_of(db, "UPDATE agc_runs SET state = 'PENDING'") == "AGC01"

    def test_payload_bytes_checked_against_digest(self, db: Db) -> None:
        # Sample: Insert bytes with a wrong digest. Get AGC01. Put the bytes with the store. Pass.
        sql = "INSERT INTO agc_payloads (tenant, digest, data) VALUES (%s, %s, %s)"
        assert sqlstate_of(db, sql, (TENANT, "c" * 64, b"order 100 shares")) == "AGC01"
        digest = db.store.put_payload(tenant=TENANT, data=b"order 100 shares")
        assert sqlstate_of(db, "UPDATE agc_payloads SET data = %s", (b"other",)) == "AGC01"
        assert db.store.get_payload(digest, tenant=TENANT) == b"order 100 shares"


@pytest.mark.postgres
class TestPostgresMigrations:
    def test_second_migrate_applies_nothing(self, db: Db) -> None:
        # Sample: Migrate an up-to-date database. Get 0.
        assert db.store.migrate() == 0
        assert len(load_migrations()) == 9

    def test_changed_migration_refused(self, db: Db) -> None:
        # Sample: Change the checksum of migration 1. Open the store. Get SCHEMA_VERSION_UNKNOWN.
        db.admin.execute("UPDATE agc_migrations SET checksum = 'x' WHERE version = 1")
        with pytest.raises(AgencoveryError) as caught:
            PostgresStore(db.dsn, schema=db.schema)
        assert caught.value.code == ErrorCode.SCHEMA_VERSION_UNKNOWN

    def test_newer_database_refused(self, db: Db) -> None:
        # Sample: Add migration 99 to the version table. Open the store. Get a version error.
        db.admin.execute(
            "INSERT INTO agc_migrations (version, name, checksum) VALUES (99, 'n', 'x')"
        )
        with pytest.raises(AgencoveryError) as caught:
            PostgresStore(db.dsn, schema=db.schema)
        assert caught.value.code == ErrorCode.SCHEMA_VERSION_UNKNOWN


@pytest.mark.postgres
class TestPostgresStore:
    def test_body_text_is_canonical_and_chain_verifies(self, db: Db) -> None:
        # Sample: Note with "Zuerich" and an emoji. Read the stored text. It equals canonical JSON.
        run_id = make_run(db.store)
        claim = db.store.claim(tenant=TENANT, worker="W1", code_revisions=[CODE])
        assert claim is not None
        body = {"city": "Z\u00fcrich \U0001f600", "lots": [1, 2], "b": None}
        db.store.append_note(run_id, 1, tenant=TENANT, app_kind="stage", body=body)
        row = db.admin.execute("SELECT body_text FROM agc_events WHERE seq = 3").fetchone()
        assert row is not None
        assert row[0] == (
            '{"app_kind":"stage","body":{"b":null,"city":"Z\u00fcrich \U0001f600","lots":[1,2]}}'
        )
        db.store.verify_chain(run_id, tenant=TENANT)

    def test_lease_uses_database_clock(self, db: Db) -> None:
        # Sample: Claim for 30 s. The lease ends 25 to 30 s after the database now().
        make_run(db.store)
        assert (
            db.store.claim(tenant=TENANT, worker="W1", code_revisions=[CODE], lease_seconds=30)
            is not None
        )
        row = db.admin.execute(
            "SELECT extract(epoch FROM lease_until - clock_timestamp()) FROM agc_runs"
        ).fetchone()
        assert row is not None
        assert 25 < float(row[0]) <= 30

    def test_race(self, db: Db) -> None:
        # Sample: Queue B and A. Race two A workers twice. Check one A owner per generation.
        foreign = make_run(db.store, "foreign", "T-BETA")
        target = make_run(db.store)
        for generation, shift in enumerate((0.0, 61.0), 1):
            barrier = threading.Barrier(2, timeout=10)

            def claim(worker: str, offset: float = shift, gate: threading.Barrier = barrier) -> int:
                store = PostgresStore(db.dsn, schema=db.schema, clock_shift=lambda: offset)
                gate.wait()
                item = store.claim(tenant=TENANT, worker=worker, code_revisions=[CODE])
                if item is None:
                    return 0
                assert item.run.run_id == target
                return item.run.generation

            with ThreadPoolExecutor(2) as pool:
                assert sorted(pool.map(claim, ["W1", "W2"])) == [0, generation]
        with pytest.raises(AgencoveryError) as exc:
            db.store.heartbeat(target, 1, tenant=TENANT, lease_seconds=30)
        assert exc.value.code == ErrorCode.STALE_GENERATION
        other = db.store.claim(tenant="T-BETA", worker="B", code_revisions=[CODE])
        assert other and other.run.run_id == foreign

    def test_parallel_claims_over_two_stores_give_distinct_runs(self, db: Db) -> None:
        # Sample: 6 PENDING runs. 6 threads on 2 stores claim. Get 6 different run IDs.
        for number in range(6):
            make_run(db.store, f"trade-{number}")
        other = PostgresStore(db.dsn, schema=db.schema)
        got: list[str] = []

        def work(store: PostgresStore, name: str) -> None:
            claim = store.claim(tenant=TENANT, worker=name, code_revisions=[CODE])
            if claim is not None:
                got.append(claim.run.run_id)

        threads = [
            threading.Thread(target=work, args=((db.store, other)[n % 2], f"W{n}"))
            for n in range(6)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        other.close()
        assert len(got) == 6
        assert len(set(got)) == 6

    def test_wrong_tenant_hides_the_run(self, db: Db) -> None:
        # Sample: Read R1 of T-ACME as T-OTHER. Get RUN_NOT_FOUND. The detail holds the ID only.
        run_id = make_run(db.store)
        with pytest.raises(AgencoveryError) as caught:
            db.store.get_run(run_id, tenant="T-OTHER")
        assert caught.value.code == ErrorCode.RUN_NOT_FOUND
        assert caught.value.detail == run_id

    def test_unreachable_database_gives_store_unavailable(self, db: Db) -> None:
        # Sample: Open a store on port 1. Get STORE_UNAVAILABLE. The detail has no host or password.
        with pytest.raises(AgencoveryError) as caught:
            PostgresStore("postgresql://nobody:secret-pw@127.0.0.1:1/none?connect_timeout=2")
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert "secret-pw" not in str(caught.value)


class TestPostgresDriver:
    def test_missing_driver_gives_clear_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Sample: Build the store with psycopg missing. Get STORE_UNAVAILABLE with the extra name.
        import importlib

        real = importlib.import_module

        def refuse(name: str, *args: Any) -> Any:
            if name.startswith("psycopg"):
                raise ImportError(name)
            return real(name, *args)

        monkeypatch.setattr(importlib, "import_module", refuse)
        with pytest.raises(AgencoveryError) as caught:
            PostgresStore("postgresql://localhost/none")
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert "agencovery[postgres]" in caught.value.detail

    def test_bad_schema_name_refused(self) -> None:
        # Sample: Open a store with schema "x; DROP TABLE". Get BAD_ARGUMENT before any connect.
        with pytest.raises(AgencoveryError) as caught:
            PostgresStore("postgresql://localhost/none", schema="x; DROP TABLE")
        assert caught.value.code == ErrorCode.BAD_ARGUMENT


@pytest.mark.postgres
class TestPostgresFixRound:
    def test_default_schema_makes_no_table_in_public(self, db: Db) -> None:
        # Sample: Open with no schema. The tables are in schema agencovery. Public has none.
        db.admin.execute("DROP SCHEMA IF EXISTS agencovery CASCADE")
        store = PostgresStore(db.dsn)
        try:
            make_run(store)
            where = db.admin.execute(
                "SELECT table_schema FROM information_schema.tables WHERE table_name = 'agc_runs'"
                " AND table_schema IN ('public', 'agencovery')"
            ).fetchall()
            assert [row[0] for row in where] == ["agencovery"]
        finally:
            store.close()
            db.admin.execute("DROP SCHEMA IF EXISTS agencovery CASCADE")

    def test_wrong_port_gives_store_unavailable_in_10_seconds(self, db: Db) -> None:
        # Sample: Open a store on a port with no server. Get STORE_UNAVAILABLE within 10 s.
        host = db.dsn.split("@")[1].split(":")[0]
        started = time.monotonic()
        with pytest.raises(AgencoveryError) as caught:
            PostgresStore(f"postgresql://nobody:pw@{host}:54499/none", schema="agc_unused")
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert time.monotonic() - started < 10

    def test_connection_has_the_default_timeouts(self, db: Db) -> None:
        # Sample: Open with the defaults. SHOW statement_timeout gives 30s. connect_timeout is 5.
        with db.store._pool.connection() as conn:
            assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "30s"
            assert conn.info.get_parameters()["connect_timeout"] == "5"

    def test_slow_statement_is_cancelled_by_the_statement_timeout(self, db: Db) -> None:
        # Sample: Open with statement_timeout 1 s. Run pg_sleep(5). Get STORE_UNAVAILABLE in 4 s.
        store = PostgresStore(db.dsn, schema=db.schema, statement_timeout=1)
        started = time.monotonic()
        try:
            with pytest.raises(AgencoveryError) as caught:
                store._run(lambda tx: tx.run("SELECT pg_sleep(5)"))
        finally:
            store.close()
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert caught.value.detail == "QueryCanceled"
        assert time.monotonic() - started < 4

    def test_call_after_close_gives_store_unavailable(self, db: Db) -> None:
        # Sample: Close the store. Call get_run. Get STORE_UNAVAILABLE "closed".
        run_id = make_run(db.store)
        db.store.close()
        with pytest.raises(AgencoveryError) as caught:
            db.store.get_run(run_id, tenant=TENANT)
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert caught.value.detail == "closed"

    def test_event_body_that_is_not_json_gives_clear_codes(self, db: Db) -> None:
        # Sample: Set body_text of seq 1 to "not json". verify_chain gives CHAIN_BROKEN.
        run_id = make_run(db.store)
        with db.admin.transaction():
            db.admin.execute("SET LOCAL session_replication_role = replica")
            db.admin.execute("UPDATE agc_events SET body_text = 'not json' WHERE seq = 1")
        with pytest.raises(AgencoveryError) as chain:
            db.store.verify_chain(run_id, tenant=TENANT)
        assert chain.value.code == ErrorCode.CHAIN_BROKEN
        with pytest.raises(AgencoveryError) as read:
            db.store.read_events(run_id, tenant=TENANT)
        assert read.value.code == ErrorCode.BAD_DIGEST

    def test_changed_process_id_gives_store_unavailable(self, db: Db) -> None:
        # Sample: Fake the pid 1 after open. Call get_run. Get STORE_UNAVAILABLE.
        run_id = make_run(db.store)
        db.store._pool.pid_of = lambda: 1
        with pytest.raises(AgencoveryError) as caught:
            db.store.get_run(run_id, tenant=TENANT)
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert "fork" in caught.value.detail

    def test_check_constraints_refuse_a_bad_kind_and_a_bad_digest(self, db: Db) -> None:
        # Sample: Insert an event of kind BOGUS and a checkpoint with digest "x". Both are refused.
        run_id = make_run(db.store)
        digest = "a" * 64
        db.admin.execute("ALTER TABLE agc_events DISABLE TRIGGER agc_events_chain")
        event = (
            "INSERT INTO agc_events (run_id, seq, v, generation, kind, at, body_text,"
            " prev_digest, digest) VALUES (%s, 99, 1, 0, %s, 't', '{}', %s, %s)"
        )
        assert sqlstate_of(db, event, (run_id, "BOGUS", digest, digest)) == "23514"
        assert sqlstate_of(db, event, (run_id, "NOTE", digest, digest)) is None
        checkpoint = "INSERT INTO agc_checkpoints VALUES (%s, 99, %s, %s, NULL, NULL, %s, %s, %s)"
        assert sqlstate_of(db, checkpoint, (run_id, "x", digest, digest, digest, digest)) == "23514"

    def test_two_first_cache_puts_keep_the_first_answer(self, db: Db) -> None:
        # Sample: Two threads put P-1 with A-1 and A-2 at one time. One answer stays. Both read it.
        run_id = make_run(db.store)
        request = b"P-1 sell 100 shares of B-77"
        answers = [b"A-1", b"A-2"]
        digests: list[str] = []
        barrier = threading.Barrier(2)

        def put(answer: bytes) -> None:
            barrier.wait()
            digests.append(
                db.store.cache_put(
                    tenant=TENANT,
                    namespace="replay",
                    request_bytes=request,
                    response_bytes=answer,
                    source_run_id=run_id,
                    source_seq=1,
                )
            )

        threads = [threading.Thread(target=put, args=(answer,)) for answer in answers]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        entry = db.store.cache_get(tenant=TENANT, namespace="replay", key_digest=digests[0])
        if entry is None or digests[0] != digests[1]:
            raise AssertionError("entry")
        if entry.response_bytes not in answers:
            raise AssertionError("answer")
        again = db.store.cache_put(
            tenant=TENANT,
            namespace="replay",
            request_bytes=request,
            response_bytes=b"A-3",
            source_run_id=run_id,
            source_seq=1,
        )
        kept = db.store.cache_get(tenant=TENANT, namespace="replay", key_digest=again)
        if kept is None or kept.response_bytes != entry.response_bytes:
            raise AssertionError("first answer kept")
