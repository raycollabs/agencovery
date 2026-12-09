from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from typing import Any, Protocol

from agencovery.model.errors import AgencoveryError, ErrorCode

_HEX = frozenset("0123456789abcdef")
DEFAULT_MAX_BLOB_BYTES = 256 * 1024 * 1024
_MISSING_CODES = frozenset({"NoSuchKey", "NotFound", "404"})


class S3Client(Protocol):
    def put_object(self, **kwargs: Any) -> Any: ...

    def get_object(self, **kwargs: Any) -> Any: ...

    def head_object(self, **kwargs: Any) -> Any: ...

    def delete_object(self, **kwargs: Any) -> Any: ...


def _is_missing(exc: Exception) -> bool:
    # Sample: An error with response code "NoSuchKey" gives True. A code "AccessDenied" gives False.
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    error = response.get("Error")
    return isinstance(error, dict) and str(error.get("Code")) in _MISSING_CODES


def _escape(text: str) -> str:
    # Sample: Escape "line1\nline2". The audit text is "line1\\nline2".
    return text.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")


def _check_text(value: object, name: str) -> str:
    # Sample: Check "op-1". It passes. Check "" or a number. Raise BAD_ARGUMENT.
    if not isinstance(value, str) or value == "" or "\x00" in value:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    return value


class S3BlobStore:
    def __init__(
        self,
        client: S3Client,
        bucket: str,
        *,
        prefix: str = "",
        max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        # Sample: Open bucket "agc-blobs" with prefix "T-ACME/". Put b"B-77 buy 100 shares".
        _check_text(bucket, "bucket")
        if not isinstance(prefix, str):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "prefix")
        if isinstance(max_blob_bytes, bool) or not isinstance(max_blob_bytes, int):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "max_blob_bytes")
        if max_blob_bytes < 0:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "max_blob_bytes")
        self._client = client
        self._bucket = bucket
        self._prefix = prefix
        self._max = max_blob_bytes
        self._clock = time.time if clock is None else clock

    def put(self, data: bytes) -> str:
        # Sample: Put b"B-77 buy 100 shares" two times. Both calls return one digest.
        if not isinstance(data, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "data")
        if len(data) > self._max:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "max_blob_bytes")
        digest = hashlib.sha256(data).hexdigest()
        try:
            self._client.put_object(Bucket=self._bucket, Key=self._key(digest), Body=data)
        except Exception:
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "put") from None
        return digest

    def get(self, digest: str) -> bytes:
        # Sample: Get a missing digest of 64 hex zeros. The code is NOT_FOUND.
        checked = self._digest(digest)
        try:
            reply = self._client.get_object(Bucket=self._bucket, Key=self._key(checked))
            data = reply["Body"].read()
        except Exception as exc:
            if _is_missing(exc):
                raise AgencoveryError(ErrorCode.NOT_FOUND, "digest") from None
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "get") from None
        if not isinstance(data, bytes) or hashlib.sha256(data).hexdigest() != checked:
            raise AgencoveryError(ErrorCode.RESTORE_DIGEST_MISMATCH, "digest")
        return data

    def exists(self, digest: str) -> bool:
        # Sample: exists of a stored digest gives True. A missing digest gives False.
        checked = self._digest(digest)
        try:
            self._client.head_object(Bucket=self._bucket, Key=self._key(checked))
        except Exception as exc:
            if _is_missing(exc):
                return False
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "exists") from None
        return True

    def delete(self, digest: str, actor: str, reason: str) -> None:
        # Sample: Delete digest D as "op-1" for "drop". One audit object is added.
        checked = self._digest(digest)
        _check_text(actor, "actor")
        _check_text(reason, "reason")
        if not self.exists(checked):
            return
        stamp = self._clock()
        line = f"{stamp}\t{checked}\t{_escape(actor)}\t{_escape(reason)}\n"
        audit_key = f"{self._prefix}audit/{stamp:.6f}-{checked}.log"
        try:
            self._client.put_object(Bucket=self._bucket, Key=audit_key, Body=line.encode("utf-8"))
            self._client.delete_object(Bucket=self._bucket, Key=self._key(checked))
        except Exception:
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "delete") from None

    def _digest(self, digest: object) -> str:
        if not isinstance(digest, str):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "digest")
        if len(digest) != 64 or any(char not in _HEX for char in digest):
            raise AgencoveryError(ErrorCode.BAD_DIGEST, "digest")
        return digest

    def _key(self, digest: str) -> str:
        return f"{self._prefix}blobs/{digest[:2]}/{digest}"
