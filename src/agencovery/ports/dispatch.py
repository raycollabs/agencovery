from collections.abc import Mapping
from typing import Any, Protocol

from agencovery.model import DispatchContext


class CancellationSignal(Protocol):
    @property
    def deadline_monotonic(self) -> float | None: ...

    def is_cancelled(self) -> bool: ...

    def wait(self, timeout: float | None = None) -> bool: ...

    def remaining_seconds(self) -> float | None: ...

    def check(self) -> None: ...


class DispatchGateway(Protocol):
    @property
    def supports_fencing(self) -> bool: ...

    def send(
        self,
        ctx: DispatchContext,
        request: Mapping[str, Any],
        cancel: CancellationSignal,
    ) -> Mapping[str, Any]: ...
