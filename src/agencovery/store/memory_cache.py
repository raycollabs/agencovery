import threading
from dataclasses import dataclass
from typing import Any

from agencovery.model import (
    AgencoveryError,
    CacheEntry,
    ErrorCode,
    payload_address,
    require_digest,
)

CacheKey = tuple[str, str, str]


def _name(value: object, name: str) -> str:
    # Sample: Check namespace "". Raise BAD_ARGUMENT. Check "replay". Return "replay".
    if not isinstance(value, str) or not value or "\x00" in value:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name) from None
    return value


def _digest(value: object, name: str) -> str:
    # Sample: Check "abc" for key_digest. Raise BAD_DIGEST with detail "key_digest".
    _name(value, name)
    try:
        return require_digest(value)
    except AgencoveryError:
        raise AgencoveryError(ErrorCode.BAD_DIGEST, name) from None


def _seq(value: object) -> int:
    # Sample: Check source_seq 7. Return 7. Check -1 or 1.5. Raise BAD_ARGUMENT.
    if type(value) is not int or value < 0:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "source_seq")
    return value


@dataclass(frozen=True)
class CacheRow:
    # Sample: Hold the entry of P-1 and the revoke pair ("U-OPS", "bad answer") or none.
    entry: CacheEntry
    revoked: tuple[str, str] | None = None


class CacheMixin:
    _lock: threading.RLock
    _payload_keys: dict[str, bytes]
    _cache: dict[CacheKey, CacheRow]

    def _get(self, run_id: str, tenant: str) -> Any:
        raise NotImplementedError

    def cache_put(
        self,
        *,
        tenant: str,
        namespace: str,
        request_bytes: bytes,
        response_bytes: bytes,
        source_run_id: str,
        source_seq: int,
    ) -> str:
        # Sample: Put prompt P-1 and answer A-1 for T-ACME in "replay". Get the key digest of P-1.
        # Sample: Put P-1 again with answer A-2. Keep A-1. Get the same key digest.
        _name(tenant, "tenant")
        _name(namespace, "namespace")
        _name(source_run_id, "source_run_id")
        _seq(source_seq)
        if not isinstance(request_bytes, bytes) or not isinstance(response_bytes, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "bytes")
        key = self._payload_keys.get(tenant)
        key_digest = payload_address(request_bytes, key)
        with self._lock:
            self._get(source_run_id, tenant)
            slot = (tenant, namespace, key_digest)
            found = self._cache.get(slot)
            if found is not None and found.revoked is None:
                if found.entry.request_bytes != request_bytes:
                    raise AgencoveryError(ErrorCode.CACHE_KEY_COLLISION, key_digest)
                return key_digest
            entry = CacheEntry(
                tenant,
                namespace,
                key_digest,
                request_bytes,
                response_bytes,
                source_run_id,
                source_seq,
                payload_address(response_bytes, key),
            )
            self._cache[slot] = CacheRow(entry)
        return key_digest

    def cache_get(self, *, tenant: str, namespace: str, key_digest: str) -> CacheEntry | None:
        # Sample: Get P-1 of T-ACME in "replay". Get the entry. Get P-1 in "tests". Get none.
        # Sample: Get a revoked entry. Get none.
        _name(tenant, "tenant")
        _name(namespace, "namespace")
        _digest(key_digest, "key_digest")
        with self._lock:
            found = self._cache.get((tenant, namespace, key_digest))
            if found is None or found.revoked is not None:
                return None
            return found.entry

    def cache_revoke(
        self, *, tenant: str, namespace: str, key_digest: str, actor: str, reason: str
    ) -> bool:
        # Sample: U-OPS revokes P-1 with reason "bad answer". Get true. Revoke again. Get false.
        _name(tenant, "tenant")
        _name(namespace, "namespace")
        _digest(key_digest, "key_digest")
        _name(actor, "actor")
        _name(reason, "reason")
        with self._lock:
            slot = (tenant, namespace, key_digest)
            found = self._cache.get(slot)
            if found is None or found.revoked is not None:
                return False
            self._cache[slot] = CacheRow(found.entry, (actor, reason))
            return True
