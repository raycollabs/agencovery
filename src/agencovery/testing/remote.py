from __future__ import annotations

import os
from multiprocessing.managers import BaseManager
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode
from agencovery.store.memory import MemoryStore
from agencovery.testing.clock import FileClock

_STORES: dict[str, MemoryStore] = {}


class StoreServer:
    def open(self, store_id: str, clock_path: str) -> None:
        # Sample: Open store memory-4 with clock.txt. Each seed has its own store and clock.
        _STORES.setdefault(store_id, MemoryStore(clock=FileClock(clock_path)))

    def call(
        self, store_id: str, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> tuple[Any, ...]:
        # Sample: Call get_run for R-1. Get ok and the view. A bad run gives RUN_NOT_FOUND.
        try:
            return ("ok", getattr(_STORES[store_id], name)(*args, **kwargs))
        except AgencoveryError as error:
            return ("error", error.code.value, error.detail)


class _Manager(BaseManager):
    pass


_Manager.register("server", callable=StoreServer, exposed=["call", "open"])


class RemoteStore:
    def __init__(self, proxy: Any, store_id: str) -> None:
        # Sample: Call write_intent with keywords. A refusal raises the same code.
        self._proxy = proxy
        self._id = store_id

    def open_remote(self, clock_path: str) -> None:
        # Sample: Open "memory-4" on the host with its clock file. Later calls reach that store.
        self._proxy.open(self._id, clock_path)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args: Any, **kwargs: Any) -> Any:
            answer = self._proxy.call(self._id, name, args, kwargs)
            if answer[0] == "ok":
                return answer[1]
            raise AgencoveryError(ErrorCode(answer[1]), answer[2])

        return method


def connect(address: Any, store_id: str, authkey: bytes) -> RemoteStore:
    # Sample: Connect to the host address with the host key. Get a store with the RunStore methods.
    manager = _Manager(address=address, authkey=authkey)
    manager.connect()
    return RemoteStore(manager.server(), store_id)  # type: ignore[attr-defined]


class StoreHost:
    def __init__(self) -> None:
        # Sample: Start a host. Two workers share one store. A killed worker does not end the host.
        # Sample: Start two hosts. Each host has its own 32-byte key.
        self.authkey = os.urandom(32)
        self._manager = _Manager(address=None, authkey=self.authkey)

    def __enter__(self) -> StoreHost:
        self._manager.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._manager.shutdown()

    @property
    def address(self) -> Any:
        return self._manager.address

    def open(self, store_id: str, clock_path: str) -> RemoteStore:
        # Sample: Open "memory-4" on the host. Get a store that all processes can reach.
        store = connect(self.address, store_id, self.authkey)
        store.open_remote(clock_path)
        return store
