from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from agencovery.model.errors import AgencoveryError, ErrorCode

_HEX = frozenset("0123456789abcdef")
DEFAULT_MAX_BLOB_BYTES = 256 * 1024 * 1024
_RETRIES = 3
_WAIT_S = 0.05


def _escape(text: str) -> str:
    # Sample: Escape "line1\nline2". The audit file gets one line "line1\\nline2".
    named = {"\\": "\\\\", "\r": "\\r", "\n": "\\n", "\t": "\\t"}
    out: list[str] = []
    for char in text:
        if char in named:
            out.append(named[char])
        elif ord(char) < 0x20 or ord(char) in {0x7F, 0x85, 0x2028, 0x2029}:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return "".join(out)


def _check_text(value: object, name: str) -> str:
    # Sample: Check "op-1". It passes. Check "" or a text with U+0000. Raise BAD_ARGUMENT.
    if not isinstance(value, str) or value == "" or "\x00" in value:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name) from None
    return value


class FilesystemBlobStore:
    def __init__(
        self,
        root: str | Path,
        *,
        max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        # Sample: Open a root. Put b"B-77 buy 100 shares". Get the same bytes.
        if isinstance(max_blob_bytes, bool) or not isinstance(max_blob_bytes, int):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "max_blob_bytes")
        if max_blob_bytes < 0:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "max_blob_bytes")
        self._root = Path(root)
        self._max = max_blob_bytes
        self._clock = time.time if clock is None else clock
        self._root.mkdir(parents=True, exist_ok=True)
        self._real_root = self._root.resolve()
        self._lock = threading.Lock()

    def put(self, data: bytes) -> str:
        # Sample: Put b"B-77 buy 100 shares" two times. Both calls return one 64-hex digest.
        if not isinstance(data, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "data")
        if len(data) > self._max:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "max_blob_bytes")
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            return self._store_bytes(data, digest)

    def _store_bytes(self, data: bytes, digest: str) -> str:
        # Sample: Store b"B-77" under its digest. A second call finds the intact file and returns.
        path = self._path(digest)
        if self._intact(path, digest):
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=digest[:8] + "-", suffix=".tmp")
        tmp = Path(name)
        try:
            view = memoryview(data)
            while len(view) > 0:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            tmp.unlink(missing_ok=True)
            raise
        os.close(fd)
        try:
            self._replace(tmp, path)
        except AgencoveryError:
            tmp.unlink(missing_ok=True)
            if self._intact(path, digest):
                return digest
            raise
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return digest

    def get(self, digest: str) -> bytes:
        # Sample: Get a missing digest of 64 hex zeros. The code is NOT_FOUND.
        checked = self._digest(digest)
        path = self._path(checked)
        if not path.is_file():
            raise AgencoveryError(ErrorCode.NOT_FOUND, "digest")
        data = self._read(path)
        if hashlib.sha256(data).hexdigest() != checked:
            raise AgencoveryError(ErrorCode.RESTORE_DIGEST_MISMATCH, "digest")
        return data

    def exists(self, digest: str) -> bool:
        # Sample: exists("abc") raises BAD_DIGEST. It does not read a file.
        return self._path(self._digest(digest)).is_file()

    def delete(self, digest: str, actor: str, reason: str) -> None:
        # Sample: Delete digest D as actor "op-1" for reason "drop". audit.log gains one line.
        checked = self._digest(digest)
        _check_text(actor, "actor")
        _check_text(reason, "reason")
        path = self._path(checked)
        if not path.is_file():
            return
        stamp = self._clock()
        line = f"{stamp}\t{checked}\t{_escape(actor)}\t{_escape(reason)}\n"
        audit = (self._root / "audit.log").resolve()
        root = self._root.resolve()
        if not audit.is_relative_to(root):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "actor")
        fd = os.open(audit, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, line.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        path.unlink(missing_ok=True)

    def list_digests(self) -> list[str]:
        # Sample: Store one blob and add name.hex.tmp. list_digests returns the blob digest.
        found: list[str] = []
        root = self._root.resolve()
        for shard in root.iterdir():
            if not shard.is_dir():
                continue
            shard_name = shard.name
            if len(shard_name) != 2 or any(char not in _HEX for char in shard_name):
                continue
            for item in shard.iterdir():
                if not item.is_file():
                    continue
                text = item.name
                if text.endswith(".tmp"):
                    continue
                if len(text) != 64 or not text.startswith(shard_name):
                    continue
                if any(char not in _HEX for char in text):
                    continue
                if not item.resolve().is_relative_to(root):
                    continue
                found.append(text)
        found.sort()
        return found

    def _read(self, path: Path) -> bytes:
        # Sample: A file is busy two times. The third read returns the bytes.
        for attempt in range(1, _RETRIES + 1):
            try:
                return path.read_bytes()
            except PermissionError:
                if attempt == _RETRIES:
                    raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "read") from None
                time.sleep(_WAIT_S)
        raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "read")

    def _intact(self, path: Path, digest: str) -> bool:
        # Sample: A file holds the bytes of digest D. The result is True. A busy file gives False.
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest() == digest
        except OSError:
            return False

    def _digest(self, digest: object) -> str:
        if not isinstance(digest, str):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "digest")
        if len(digest) != 64 or any(char not in _HEX for char in digest):
            raise AgencoveryError(ErrorCode.BAD_DIGEST, "digest")
        return digest

    def _path(self, digest: str) -> Path:
        return self._real_root / digest[:2] / digest

    def _replace(self, src: Path, dst: Path) -> None:
        # Sample: os.replace fails two times. The third call stores the blob.
        last: OSError | None = None
        for attempt in range(1, _RETRIES + 1):
            try:
                os.replace(src, dst)
            except OSError as exc:
                last = exc
                if attempt == _RETRIES:
                    break
                time.sleep(_WAIT_S)
            else:
                return
        raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "replace") from last
