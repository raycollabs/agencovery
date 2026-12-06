import threading
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode
from agencovery.ports import RunStore

ENTRY_POINT_GROUP = "agencovery.adapters"


@dataclass(frozen=True)
class AdapterDescriptor:
    name: str
    port: str
    version: str
    capabilities: frozenset[str]
    schemes: tuple[str, ...]
    factory: Callable[[str], Any]


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_name: dict[str, AdapterDescriptor] = {}

    def register(self, descriptor: AdapterDescriptor) -> None:
        # Sample: Register "memory" with scheme "memory". Open "memory://" later. Get a store.
        with self._lock:
            if self._by_name.get(descriptor.name) == descriptor:
                return
            for other in self._by_name.values():
                same_scheme = set(other.schemes) & set(descriptor.schemes)
                if other.name == descriptor.name or (other.port == descriptor.port and same_scheme):
                    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, descriptor.name)
            self._by_name[descriptor.name] = descriptor

    def deregister(self, name: str) -> None:
        # Sample: Deregister "memory". Open "memory://". Raise UNKNOWN_ADAPTER.
        with self._lock:
            self._by_name.pop(name, None)

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._by_name)

    def get(self, name: str) -> AdapterDescriptor:
        with self._lock:
            found = self._by_name.get(name)
        if found is None:
            raise AgencoveryError(ErrorCode.UNKNOWN_ADAPTER, name)
        return found

    def load_entry_points(self) -> None:
        for point in entry_points(group=ENTRY_POINT_GROUP):
            loaded = point.load()
            if isinstance(loaded, AdapterDescriptor):
                self.register(loaded)

    def open_store(self, url: str) -> RunStore:
        # Sample: Open "postgresql://host/db" with no postgres adapter. Raise STORE_UNAVAILABLE.
        scheme = url.split(":", 1)[0]
        with self._lock:
            matches = [
                d for d in self._by_name.values() if d.port == "RunStore" and scheme in d.schemes
            ]
        if not matches:
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, f"no adapter for {scheme}")
        try:
            store: RunStore = matches[0].factory(url)
            store.health()
        except AgencoveryError:
            raise
        except Exception as error:
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from error
        return store


default_registry = Registry()
