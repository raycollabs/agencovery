from collections.abc import Callable
from typing import TypeVar

from agencovery.store.postgres.conn import Pool, Tx, run_in_tx

T = TypeVar("T")


class Base:
    _pool: Pool
    _shift: Callable[[], float] | None

    def _expire_payloads(self) -> None:
        raise NotImplementedError

    def _run(self, work: Callable[[Tx], T]) -> T:
        # Sample: Run work for 1 call. The call is 1 transaction. A raise rolls it back.
        return run_in_tx(self._pool, self._shift, work)
