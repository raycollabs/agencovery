from collections.abc import Callable, Mapping

from agencovery import __version__
from agencovery.model import AgencoveryError, ErrorCode
from agencovery.ports import RunStore
from agencovery.registry import AdapterDescriptor
from agencovery.store.postgres.conn import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S, Pool
from agencovery.store.postgres.migrate import apply_migrations
from agencovery.store.postgres.ops_cache import CacheOps
from agencovery.store.postgres.ops_effects import EffectOps
from agencovery.store.postgres.ops_flow import FlowOps
from agencovery.store.postgres.ops_fork import ForkOps
from agencovery.store.postgres.ops_gate import GateOps
from agencovery.store.postgres.ops_payload import PayloadOps
from agencovery.store.postgres.ops_read import ReadOps
from agencovery.store.postgres.ops_review import ReviewOps
from agencovery.store.postgres.ops_run import RunOps


class PostgresStore(
    RunOps, ReadOps, EffectOps, FlowOps, ReviewOps, PayloadOps, GateOps, ForkOps, CacheOps
):
    def __init__(
        self,
        dsn: str,
        *,
        clock_shift: Callable[[], float] | None = None,
        migrate: bool = True,
        pool_size: int = 8,
        schema: str | None = None,
        connect_timeout: float = CONNECT_TIMEOUT_S,
        statement_timeout: float = STATEMENT_TIMEOUT_S,
        payload_keys: Mapping[str, bytes] | None = None,
        payload_retention_seconds: int | None = None,
    ) -> None:
        # Sample: Open "postgresql://host/db" with no psycopg. Get STORE_UNAVAILABLE at once.
        self._pool = Pool(
            dsn,
            pool_size,
            schema,
            connect_timeout=connect_timeout,
            statement_timeout=statement_timeout,
        )
        self._shift = clock_shift
        self._payload_keys = dict(payload_keys or {})
        self._payload_retention = payload_retention_seconds
        if migrate:
            self.migrate()

    def migrate(self) -> int:
        # Sample: Open an empty database. Migrate. Get 2. Migrate again. Get 0.
        try:
            with self._pool.connection() as conn:
                return apply_migrations(conn, self._pool.schema)
        except self._pool.driver.Error as error:
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from None

    def close(self) -> None:
        self._pool.close()


def open_postgres(url: str) -> RunStore:
    # Sample: Open "postgresql://host/db". Get a migrated store. Open it again. Get a second pool.
    store: RunStore = PostgresStore(url)
    return store


DESCRIPTOR = AdapterDescriptor(
    name="store.postgres",
    port="RunStore",
    version=__version__,
    capabilities=frozenset({"durable", "multi-process"}),
    schemes=("postgres", "postgresql"),
    factory=open_postgres,
)
