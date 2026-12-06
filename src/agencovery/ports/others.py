from pathlib import Path
from typing import Any, Protocol

from agencovery.model import ProbeResult


class BlobStore(Protocol):
    def put(self, data: bytes) -> str: ...

    def get(self, digest: str) -> bytes: ...

    def exists(self, digest: str) -> bool: ...

    def delete(self, digest: str, actor: str, reason: str) -> None: ...


class Snapshotter(Protocol):
    def save(self, path: Path) -> tuple[str, str]: ...

    def restore(self, blob_digest: str, target: Path) -> str: ...


class Redactor(Protocol):
    def redact(self, value: Any) -> tuple[Any, list[str]]: ...


class Pricer(Protocol):
    def reserve(self, request: dict[str, Any]) -> int: ...


class Reconciler(Protocol):
    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult: ...
