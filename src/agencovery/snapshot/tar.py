from __future__ import annotations

import hashlib
import io
import os
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path
from typing import NoReturn

from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.ports.others import BlobStore

DEFAULT_MAX_FILES = 10_000
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
FILE_MODE = 0o644
FILE_EXEC_MODE = 0o755
DIR_MODE = 0o755
FRAME_MAGIC = b"AGW1"
DETAIL_LIMIT = 200
RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{number}" for number in range(1, 10)}
    | {f"lpt{number}" for number in range(1, 10)}
)


def workspace_frame(records: list[tuple[str, int, int, bytes]]) -> bytes:
    # Sample: Frame zero records. The bytes start with AGW1 and a zero count.
    body = bytearray(FRAME_MAGIC)
    body += len(records).to_bytes(4, "big")
    for path, mode, size, content_sha in records:
        raw = path.encode("utf-8")
        body += len(raw).to_bytes(4, "big")
        body += raw
        body += mode.to_bytes(4, "big")
        body += size.to_bytes(8, "big")
        body += content_sha
    return bytes(body)


def workspace_digest(records: list[tuple[str, int, int, bytes]]) -> str:
    # Sample: Digest an empty record list. Call it twice. Both texts are equal.
    return hashlib.sha256(workspace_frame(records)).hexdigest()


def _detail(text: str) -> str:
    # Sample: Trim a 201-character path. The result has 200 characters and no NUL.
    return text.replace("\x00", "")[:DETAIL_LIMIT]


def _invalid(text: str) -> NoReturn:
    # Sample: Raise SNAPSHOT_PATH_INVALID for path "lots/lot-1.json".
    raise AgencoveryError(ErrorCode.SNAPSHOT_PATH_INVALID, _detail(text))


def _file_mode(mode_bits: int) -> int:
    # Sample: A mode with the user execute bit gives 0o755. A plain file gives 0o644.
    if mode_bits & stat.S_IXUSR:
        return FILE_EXEC_MODE
    return FILE_MODE


def _unsafe_name(name: str) -> bool:
    # Sample: "../escape.txt" is unsafe. "lots/lot-1.json" is safe.
    if "\x00" in name or ":" in name:
        return True
    if name.startswith(("/", "\\")):
        return True
    parts = name.replace("\\", "/").split("/")
    for part in parts:
        if part in {"", ".", ".."} or part.endswith((".", " ")):
            return True
        if part.split(".")[0].lower() in RESERVED_NAMES:
            return True
    return False


class TarSnapshotter:
    def __init__(
        self,
        store: BlobStore,
        *,
        max_files: int = DEFAULT_MAX_FILES,
        max_bytes: int = DEFAULT_MAX_BYTES,
        skip: tuple[str, ...] = (),
    ) -> None:
        # Sample: Build a snapshotter with max_files 1. The default skip list is empty.
        self._store = store
        self._max_files = max_files
        self._max_bytes = max_bytes
        self._skip = tuple(item.replace("\\", "/").strip("/") for item in skip)

    def save(self, path: Path) -> tuple[str, str]:
        # Sample: Save a folder with booking.md. Get a blob digest and a workspace digest.
        records = self._scan(path)
        blob = self._tar_bytes(path, records)
        blob_digest = self._store.put(blob)
        return blob_digest, workspace_digest(records)

    def restore(
        self,
        blob_digest: str,
        target: Path,
        *,
        expected_workspace_digest: str | None = None,
    ) -> str:
        # Sample: Restore a missing digest. Get SNAPSHOT_MISSING. The target stays absent.
        if not self._store.exists(blob_digest):
            raise AgencoveryError(ErrorCode.SNAPSHOT_MISSING, _detail(blob_digest))
        data = self._store.get(blob_digest)
        if hashlib.sha256(data).hexdigest() != blob_digest:
            raise AgencoveryError(ErrorCode.RESTORE_DIGEST_MISMATCH, "blob digest")
        if len(data) > self._max_bytes:
            _invalid("total size")
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        for stale in parent.glob(f"{target.name}.agc-new-*"):
            shutil.rmtree(stale, ignore_errors=True)
        temporary = Path(tempfile.mkdtemp(prefix=f"{target.name}.agc-new-", dir=parent))
        try:
            self._extract(data, temporary)
            digest = workspace_digest(self._scan(temporary))
            if expected_workspace_digest is not None and digest != expected_workspace_digest:
                raise AgencoveryError(ErrorCode.RESTORE_DIGEST_MISMATCH, "workspace digest")
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        self._replace(temporary, target)
        return digest

    def _skipped(self, relative: str) -> bool:
        # Sample: Skip list ("booking.md",) skips booking.md. It does not skip lots/lot-1.json.
        return any(relative == item or relative.startswith(item + "/") for item in self._skip)

    def _scan(self, root: Path) -> list[tuple[str, int, int, bytes]]:
        # Sample: Scan booking.md with text "B-77". Get one record. The mode is 0o644.
        records: list[tuple[str, int, int, bytes]] = []
        total = 0
        for current, dir_names, file_names in os.walk(root, followlinks=False):
            self._keep_dirs(root, current, dir_names)
            for name in dir_names:
                relative = (Path(current) / name).relative_to(root).as_posix()
                if self._skipped(relative):
                    continue
                self._add_count(len(records))
                records.append((relative, DIR_MODE, 0, hashlib.sha256(b"").digest()))
            for name in file_names:
                file_path = Path(current) / name
                relative = file_path.relative_to(root).as_posix()
                if self._skipped(relative):
                    continue
                info = file_path.lstat()
                self._refuse_special(relative, info)
                self._add_count(len(records))
                size, content_sha, total = self._hash_file(file_path, total)
                records.append((relative, _file_mode(info.st_mode), size, content_sha))
        records.sort(key=lambda item: item[0])
        seen: set[str] = set()
        for relative, _mode, _size, _sha in records:
            if _unsafe_name(relative) or relative.casefold() in seen:
                _invalid(relative)
            seen.add(relative.casefold())
        return records

    def _keep_dirs(self, root: Path, current: str, dir_names: list[str]) -> None:
        # Sample: A symlink directory is refused. os.walk does not enter it.
        kept: list[str] = []
        for name in dir_names:
            directory = Path(current) / name
            relative = directory.relative_to(root).as_posix()
            if self._skipped(relative):
                continue
            info = directory.lstat()
            self._refuse_special(relative, info)
            kept.append(name)
        dir_names[:] = kept

    def _refuse_special(self, relative: str, info: os.stat_result) -> None:
        # Sample: A symbolic link gives SNAPSHOT_PATH_INVALID. A normal file passes.
        mode = info.st_mode
        if stat.S_ISLNK(mode):
            _invalid(relative)
        if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            _invalid(relative)
        if stat.S_ISREG(mode) and info.st_nlink > 1:
            _invalid(relative)

    def _add_count(self, count: int) -> None:
        # Sample: max_files 1 and a second entry gives SNAPSHOT_PATH_INVALID.
        if count >= self._max_files:
            _invalid("file count")

    def _hash_file(self, path: Path, total: int) -> tuple[int, bytes, int]:
        # Sample: Hash b"B-77". The size is 4. The total grows by 4.
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                total += len(chunk)
                if total > self._max_bytes:
                    _invalid("total size")
                digest.update(chunk)
        return size, digest.digest(), total

    def _tar_bytes(self, root: Path, records: list[tuple[str, int, int, bytes]]) -> bytes:
        # Sample: Tar booking.md. The member time, user and group are 0.
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:", format=tarfile.USTAR_FORMAT) as archive:
            for relative, mode, size, _content_sha in records:
                info = tarfile.TarInfo(relative)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = mode
                source = root / relative
                if source.is_dir():
                    info.type = tarfile.DIRTYPE
                    info.size = 0
                    archive.addfile(info)
                    continue
                info.type = tarfile.REGTYPE
                info.size = size
                with source.open("rb") as handle:
                    archive.addfile(info, handle)
        return buffer.getvalue()

    def _extract(self, data: bytes, temporary: Path) -> None:
        # Sample: A member named "../escape.txt" gives SNAPSHOT_PATH_INVALID. No file is written.
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
                self._read_archive(archive, temporary)
        except tarfile.TarError:
            _invalid("tar")

    def _read_archive(self, archive: tarfile.TarFile, temporary: Path) -> None:
        # Sample: Read two members with max_files 1. The second member is refused.
        total = 0
        seen: set[str] = set()
        for count, member in enumerate(archive.getmembers(), start=1):
            if _unsafe_name(member.name):
                _invalid(member.name)
            folded = member.name.rstrip("/").casefold()
            if folded in seen:
                _invalid(member.name)
            seen.add(folded)
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                _invalid(member.name)
            if not member.isfile() and not member.isdir():
                _invalid(member.name)
            if count > self._max_files:
                _invalid("file count")
            total += member.size
            if total > self._max_bytes:
                _invalid("total size")
            try:
                self._write_member(archive, member, temporary)
            except OSError:
                _invalid(member.name)

    def _write_member(
        self, archive: tarfile.TarFile, member: tarfile.TarInfo, temporary: Path
    ) -> None:
        # Sample: Write lots/lot-1.json under the temp folder. The path stays inside it.
        parts = member.name.replace("\\", "/").split("/")
        destination = temporary.joinpath(*parts)
        root = temporary.resolve()
        if not destination.resolve().is_relative_to(root):
            _invalid(member.name)
        if member.isdir():
            destination.mkdir(parents=True, exist_ok=True)
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = archive.extractfile(member)
        if source is None:
            _invalid(member.name)
        written = 0
        with destination.open("wb") as handle:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > self._max_bytes:
                    _invalid("total size")
                handle.write(chunk)
        os.chmod(destination, _file_mode(member.mode))

    def _replace(self, temporary: Path, target: Path) -> None:
        # Sample: Move the temp folder onto target. The previous target is removed after the move.
        backup = target.with_name(f"{target.name}.agc-old")
        if backup.exists() and not target.exists():
            backup.rename(target)
        if backup.exists():
            shutil.rmtree(backup)
        if target.exists():
            target.rename(backup)
        try:
            temporary.rename(target)
        except OSError:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if backup.exists():
            shutil.rmtree(backup)
