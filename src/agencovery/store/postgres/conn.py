import contextlib
import importlib
import os
import queue
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, TypeVar

from agencovery.model import AgencoveryError, ErrorCode

T = TypeVar("T")
GUARD_STATE = "AGC01"
RETRY_STATES = ("40P01", "40001")
RETRY_LIMIT = 3
LOCK_TIMEOUT_MS = 20_000
DEFAULT_SCHEMA = "agencovery"
CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT_S = 30
SCHEMA_PATTERN = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def load_driver() -> tuple[Any, Any]:
    # Sample: Build the store with no psycopg. Raise STORE_UNAVAILABLE with an install hint.
    try:
        return importlib.import_module("psycopg"), importlib.import_module("psycopg.rows")
    except ImportError:
        raise AgencoveryError(
            ErrorCode.STORE_UNAVAILABLE, "psycopg is missing; install agencovery[postgres]"
        ) from None


class Tx:
    # Sample: Read now() twice in one transaction. Get the same moment. The store clock is the DB.
    def __init__(self, cur: Any, shift: Callable[[], float] | None) -> None:
        self._cur = cur
        self._shift = shift
        self._now: datetime | None = None
        self.tails: dict[str, tuple[int, str] | None] = {}

    def now(self) -> datetime:
        if self._now is None:
            row = self._cur.execute("SELECT clock_timestamp() AS t").fetchone()
            moment: datetime = row["t"]
            if self._shift is not None:
                moment = moment + timedelta(seconds=self._shift())
            self._now = moment
        return self._now

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row: dict[str, Any] | None = self._cur.execute(sql, params).fetchone()
        return row

    def all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self._cur.execute(sql, params).fetchall()
        return rows

    def run(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self._cur.execute(sql, params)


class Pool:
    def __init__(
        self,
        dsn: str,
        size: int,
        schema: str | None = None,
        *,
        connect_timeout: float = CONNECT_TIMEOUT_S,
        statement_timeout: float = STATEMENT_TIMEOUT_S,
    ) -> None:
        # Sample: Make a pool with schema "agc_t1". Each connection has search_path agc_t1.
        schema = DEFAULT_SCHEMA if schema is None else schema
        if SCHEMA_PATTERN.fullmatch(schema) is None:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "schema")
        if connect_timeout <= 0 or statement_timeout <= 0:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "timeout")
        self._driver, rows = load_driver()
        self.schema = schema
        self._connect_timeout = max(1, round(connect_timeout))
        self._statement_ms = max(1, round(statement_timeout * 1000))
        self._row_factory = rows.dict_row
        self._dsn = dsn
        self._pid = os.getpid()
        self.pid_of: Callable[[], int] = os.getpid
        self._closed = False
        self._idle: queue.LifoQueue[Any] = queue.LifoQueue()
        self._slots = threading.BoundedSemaphore(size)
        self._lock = threading.Lock()
        self._all: list[Any] = []

    @property
    def driver(self) -> Any:
        return self._driver

    def _open(self) -> Any:
        conn = self._driver.connect(
            self._dsn,
            row_factory=self._row_factory,
            connect_timeout=self._connect_timeout,
            options=(
                f"-c lock_timeout={LOCK_TIMEOUT_MS} -c statement_timeout={self._statement_ms}"
                f" -c timezone=UTC -c search_path={self.schema}"
            ),
        )
        with self._lock:
            self._all.append(conn)
        return conn

    @contextmanager
    def connection(self) -> Iterator[Any]:
        # Sample: Take 1 connection. Use it. Return it. The next call reuses it.
        if self._closed:
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "closed")
        if self.pid_of() != self._pid:
            detail = "process changed; open a new store after fork"
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, detail)
        self._slots.acquire()
        conn = None
        try:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                conn = self._open()
            yield conn
        finally:
            if conn is not None:
                if conn.closed or conn.info.transaction_status != 0:
                    self._discard(conn)
                else:
                    self._idle.put(conn)
            self._slots.release()

    def _discard(self, conn: Any) -> None:
        try:
            conn.close()
        finally:
            with self._lock:
                if conn in self._all:
                    self._all.remove(conn)

    def close(self) -> None:
        # Sample: Close the pool. Take a connection. Get STORE_UNAVAILABLE "closed".
        self._closed = True
        with self._lock:
            conns, self._all = self._all, []
        for conn in conns:
            with contextlib.suppress(Exception):
                conn.close()
        while not self._idle.empty():
            self._idle.get_nowait()


def run_in_tx(pool: Pool, shift: Callable[[], float] | None, work: Callable[[Tx], T]) -> T:
    # Sample: Run work that raises BAD_ARGUMENT after one INSERT. The INSERT rolls back.
    driver = pool.driver
    attempt = 0
    while True:
        attempt += 1
        try:
            with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
                return work(Tx(cur, shift))
        except AgencoveryError:
            raise
        except driver.Error as error:
            state = getattr(error, "sqlstate", None)
            if state in RETRY_STATES and attempt < RETRY_LIMIT:
                continue
            if state == GUARD_STATE:
                detail = "guard refused a change"
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, detail) from None
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from None
