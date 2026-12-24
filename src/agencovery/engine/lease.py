import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

from agencovery.model import AgencoveryError, ErrorCode
from agencovery.ports import RunStore

_R = TypeVar("_R")
FATAL_CODES = frozenset({ErrorCode.STALE_GENERATION, ErrorCode.RUN_NOT_FOUND})


class LeaseKeeper:
    def __init__(
        self,
        store: RunStore,
        *,
        tenant: str,
        run_id: str,
        generation: int,
        lease_seconds: int = 30,
        interval: float | None = None,
        retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        deadline_monotonic: float | None = None,
    ) -> None:
        # Sample: Keep R-TRADE-0042 generation 1 with a 30 s lease. The beat comes every 10 s.
        self.store = store
        self.tenant = tenant
        self.run_id = run_id
        self.generation = generation
        self.lease_seconds = lease_seconds
        self.interval = lease_seconds / 3 if interval is None else interval
        self.retries = retries
        self._sleep = sleep
        self._monotonic = monotonic
        self.deadline_monotonic = deadline_monotonic
        self._last_ok = monotonic()
        self._lost = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def mark_lost(self) -> None:
        self._lost.set()

    def cancel(self) -> None:
        self._lost.set()

    def is_cancelled(self) -> bool:
        if self._lost.is_set():
            return True
        if self.deadline_monotonic is not None and self._monotonic() >= self.deadline_monotonic:
            self._lost.set()
            return True
        return False

    def wait_cancel(self, timeout: float | None = None) -> bool:
        remaining = self.remaining_seconds()
        if remaining is not None:
            timeout = remaining if timeout is None else min(timeout, remaining)
        return self._lost.wait(timeout) or self.is_cancelled()

    def remaining_seconds(self) -> float | None:
        if self.deadline_monotonic is None:
            return None
        return max(0.0, self.deadline_monotonic - self._monotonic())

    def check(self) -> None:
        # Sample: Heartbeat fails with STALE_GENERATION. The next check raises STALE_GENERATION.
        if self._lost.is_set():
            raise AgencoveryError(ErrorCode.STALE_GENERATION, self.run_id)

    def heartbeat_once(self) -> bool:
        # Sample: Beat at 10:00:10. Lease moves to 10:00:40. Get True. After a takeover get False.
        if self.is_cancelled():
            return False
        try:
            self.store.heartbeat(
                self.run_id, self.generation, tenant=self.tenant, lease_seconds=self.lease_seconds
            )
        except AgencoveryError as error:
            unavailable = error.code == ErrorCode.STORE_UNAVAILABLE
            if unavailable and self._monotonic() - self._last_ok < self.lease_seconds:
                return False
            self.mark_lost()
            return False
        except Exception:
            self.mark_lost()
            return False
        self._last_ok = self._monotonic()
        return True

    def call(self, fn: Callable[..., _R], /, *args: Any, **kwargs: Any) -> _R:
        # Sample: Call write_intent. The store says STORE_UNAVAILABLE once. The second try works.
        # Sample: Call write_receipt as generation 1 after a takeover. Raise STALE_GENERATION.
        tries = 0
        while True:
            self.check()
            try:
                return fn(*args, **kwargs)
            except AgencoveryError as error:
                if error.code in FATAL_CODES:
                    self.mark_lost()
                if error.code != ErrorCode.STORE_UNAVAILABLE or tries >= self.retries:
                    raise
                tries += 1
                self._sleep(0.05 * tries)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.heartbeat_once()
            if self._lost.is_set():
                return

    def start(self) -> None:
        # Sample: Start two times. One thread runs. Stop two times. The thread is joined.
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"lease-{self.run_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)

    def __enter__(self) -> "LeaseKeeper":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
