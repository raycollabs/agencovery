from __future__ import annotations

import base64
import json
from pathlib import Path

from agencovery.model import AgencoveryError, ErrorCode, digest_of, sha256_hex


class FakeBlobStore:
    def __init__(self) -> None:
        # Sample: Put b"tar of C1". Get its SHA-256. Get it back. Delete it with actor and reason.
        self.data: dict[str, bytes] = {}
        self.audit: list[tuple[str, str, str]] = []

    def put(self, data: bytes) -> str:
        digest = sha256_hex(data)
        self.data[digest] = data
        return digest

    def get(self, digest: str) -> bytes:
        if digest not in self.data:
            raise AgencoveryError(ErrorCode.BLOB_NOT_FOUND, digest)
        return self.data[digest]

    def exists(self, digest: str) -> bool:
        return digest in self.data

    def delete(self, digest: str, actor: str, reason: str) -> None:
        # Sample: Delete D9 as agencovery-sweep. The audit list has one row. A second delete raises.
        if digest not in self.data:
            raise AgencoveryError(ErrorCode.BLOB_NOT_FOUND, digest)
        del self.data[digest]
        self.audit.append((digest, actor, reason))


class FakeSnapshotter:
    def __init__(self, blobs: FakeBlobStore) -> None:
        # Sample: Save a folder with booking.md. Restore it to a new folder. Digests are equal.
        self.blobs = blobs
        self.fail_with: ErrorCode | None = None
        self.wrong_digest = False
        self.saved = 0

    @staticmethod
    def digest_of_files(files: dict[str, bytes]) -> str:
        return digest_of([[p, len(c), sha256_hex(c)] for p, c in sorted(files.items())])

    def save(self, path: Path) -> tuple[str, str]:
        # Sample: Save booking.md of 25 bytes. The blob holds the file. The count of saves is 1.
        files = {
            p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()
        }
        packed = {p: base64.b64encode(c).decode() for p, c in files.items()}
        blob = self.blobs.put(json.dumps(packed, sort_keys=True).encode())
        self.saved += 1
        return blob, self.digest_of_files(files)

    def restore(self, blob_digest: str, target: Path) -> str:
        # Sample: Set fail_with SNAPSHOT_MISSING. Restore raises it. Set wrong_digest. Restore lies.
        if self.fail_with is not None:
            raise AgencoveryError(self.fail_with, blob_digest)
        packed = json.loads(self.blobs.get(blob_digest))
        files = {p: base64.b64decode(c) for p, c in packed.items()}
        for name, content in files.items():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(content)
        return "0" * 64 if self.wrong_digest else self.digest_of_files(files)
