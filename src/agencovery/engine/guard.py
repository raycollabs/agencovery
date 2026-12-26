import threading
from collections.abc import Iterator
from contextlib import contextmanager

from agencovery.model import AgencoveryError, ErrorCode


class StepGuard:
    def __init__(self) -> None:
        # Sample: No step runs. A checkpoint can start.
        self._ready = threading.Condition()
        self._running: set[str] = set()
        self._paused_by: int | None = None

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        # Sample: Thread 1 runs "pay". Thread 2 starts "pay". Raise OPERATION_CONFLICT. One send.
        # Sample: A checkpoint runs. Step "pay" waits. It starts in the new segment.
        with self._ready:
            if self._paused_by == threading.get_ident():
                raise AgencoveryError(ErrorCode.OPEN_INTENT, "step inside a checkpoint")
            self._ready.wait_for(lambda: self._paused_by is None)
            if name in self._running:
                raise AgencoveryError(ErrorCode.OPERATION_CONFLICT, f"step is running: {name}")
            self._running.add(name)
        try:
            yield
        finally:
            with self._ready:
                self._running.discard(name)

    @contextmanager
    def pause(self) -> Iterator[None]:
        # Sample: Step "pay" runs. Start a checkpoint. Raise OPEN_INTENT.
        with self._ready:
            if self._running or self._paused_by is not None:
                raise AgencoveryError(ErrorCode.OPEN_INTENT, "a step is running")
            self._paused_by = threading.get_ident()
        try:
            yield
        finally:
            with self._ready:
                self._paused_by = None
                self._ready.notify_all()
