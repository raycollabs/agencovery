import functools
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Concatenate, ParamSpec, TypeVar

from agencovery import __version__
from agencovery.model import AgencoveryError, ErrorCode
from agencovery.ports import RunStore
from agencovery.registry import AdapterDescriptor
from agencovery.store.memory import MemoryStore
from agencovery.store.sqlite.maps import (
    AuditList,
    CacheMap,
    ExpiryMap,
    PayloadMap,
    RequestMap,
    RunMap,
    Session,
    SessionRef,
)
from agencovery.store.sqlite.migrate import connect, migrate
from agencovery.store.sqlite.write import flush_run

P = ParamSpec("P")
R = TypeVar("R")


def _atomic(fn: Callable[Concatenate[Any, P], R]) -> Callable[Concatenate[Any, P], R]:
    # Sample: Call create_run. Run it in one BEGIN IMMEDIATE transaction. Roll back on a raise.
    def wrapper(self: Any, /, *args: P.args, **kwargs: P.kwargs) -> R:
        result: R = self._transact(lambda: fn(self, *args, **kwargs))
        return result

    functools.update_wrapper(wrapper, fn)
    return wrapper


class SqliteStore(MemoryStore):
    # Sample: Open "agc.db". Claim R-TRADE-0042 from two stores. One gets generation 1.
    def __init__(
        self,
        path: str,
        clock: Callable[[], datetime] | None = None,
        *,
        payload_keys: Mapping[str, bytes] | None = None,
        payload_retention_seconds: int | None = None,
    ) -> None:
        super().__init__(
            clock, payload_keys=payload_keys, payload_retention_seconds=payload_retention_seconds
        )
        self._closed = False
        self._conn = connect(path)
        try:
            migrate(self._conn)
        except BaseException:
            self._conn.close()
            raise
        self._ref = SessionRef()
        self._runs = RunMap(self._ref)
        self._requests = RequestMap(self._ref)
        self._payloads = PayloadMap(self._ref)
        self._payload_expiry = ExpiryMap(self._ref)
        self._purge_audit = AuditList(self._ref)
        self._cache = CacheMap(self._ref)

    def close(self) -> None:
        # Sample: Close the store. A later call raises STORE_UNAVAILABLE.
        with self._lock:
            self._closed = True
            self._conn.close()

    def list_run_ids(self, tenant: str | None = None) -> list[tuple[str, str]]:
        # Sample: Store R-TRADE-0042 of T-ACME and R-TRADE-0043 of T-BETA. Get both pairs in order.
        # Sample: Ask with tenant T-BETA. Get only the pair of R-TRADE-0043.
        with self._lock:
            if self._closed:
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "closed")
            try:
                query = "SELECT tenant, run_id FROM runs"
                args: tuple[str, ...] = ()
                if tenant is not None:
                    query += " WHERE tenant = ?"
                    args = (tenant,)
                rows = self._conn.execute(query + " ORDER BY rowid", args)
                return [(str(t), str(r)) for t, r in rows.fetchall()]
            except sqlite3.Error as error:
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from error

    def _transact(self, work: Callable[[], R]) -> R:
        # Sample: Refuse a call. Roll back. Read the run. Get the state from before the call.
        with self._lock:
            if self._closed:
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "closed")
            if self._ref.session is not None:
                return work()
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._ref.session = session = Session(self._conn)
                result = work()
                for run_id, run in session.runs.items():
                    flush_run(self._conn, run, session.snaps[run_id])
                self._conn.execute("COMMIT")
                return result
            except sqlite3.Error as error:
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from error
            finally:
                self._ref.session = None
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")

    def health(self) -> None:
        # Sample: Check a store with a closed file. Raise STORE_UNAVAILABLE.
        self._transact(lambda: self._conn.execute("SELECT 1").fetchone() and None)

    create_run = _atomic(MemoryStore.create_run)
    get_run = _atomic(MemoryStore.get_run)
    claim = _atomic(MemoryStore.claim)
    check_dispatch = _atomic(MemoryStore.check_dispatch)
    heartbeat = _atomic(MemoryStore.heartbeat)
    read_events = _atomic(MemoryStore.read_events)
    read_effects = _atomic(MemoryStore.read_effects)
    verify_chain = _atomic(MemoryStore.verify_chain)
    write_intent = _atomic(MemoryStore.write_intent)
    write_receipt = _atomic(MemoryStore.write_receipt)
    write_resolved = _atomic(MemoryStore.write_resolved)
    append_note = _atomic(MemoryStore.append_note)
    append_engine_event = _atomic(MemoryStore.append_engine_event)
    checkpoint = _atomic(MemoryStore.checkpoint)
    latest_checkpoint = _atomic(MemoryStore.latest_checkpoint)
    end = _atomic(MemoryStore.end)
    request_cancel = _atomic(MemoryStore.request_cancel)
    mark_review = _atomic(MemoryStore.mark_review)
    resolve_review = _atomic(MemoryStore.resolve_review)
    put_payload = _atomic(MemoryStore.put_payload)
    get_payload = _atomic(MemoryStore.get_payload)
    purge_payloads = _atomic(MemoryStore.purge_payloads)
    sweep = _atomic(MemoryStore.sweep)
    open_gate = _atomic(MemoryStore.open_gate)
    decide_gate = _atomic(MemoryStore.decide_gate)
    set_timer = _atomic(MemoryStore.set_timer)
    fire_due_timers = _atomic(MemoryStore.fire_due_timers)
    expire_due_gates = _atomic(MemoryStore.expire_due_gates)
    cache_put = _atomic(MemoryStore.cache_put)
    cache_get = _atomic(MemoryStore.cache_get)
    cache_revoke = _atomic(MemoryStore.cache_revoke)
    fork_run = _atomic(MemoryStore.fork_run)


def open_sqlite(url: str) -> RunStore:
    # Sample: Open "sqlite:///tmp/agc.db". Get a store on /tmp/agc.db. Open it again. Same data.
    path = url.removeprefix("sqlite://")
    if len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return SqliteStore(path)


DESCRIPTOR = AdapterDescriptor(
    name="store.sqlite",
    port="RunStore",
    version=__version__,
    capabilities=frozenset({"single-host", "durable"}),
    schemes=("sqlite",),
    factory=open_sqlite,
)
