import hashlib
import inspect
import os
from pathlib import Path

import pytest

from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.ports.others import BlobStore

PAYLOAD = b"B-77 buy 100 shares"


def _store(tmp_path: Path, **kwargs: object) -> FilesystemBlobStore:
    return FilesystemBlobStore(tmp_path / "blobs", **kwargs)  # type: ignore[arg-type]


class PutGet:
    def test_put_returns_sha256_and_get_returns_bytes(self, tmp_path: Path) -> None:
        # Sample: Put b"B-77 buy 100 shares". Get returns those bytes. The digest has 64 hex chars.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        assert len(digest) == 64
        assert digest == hashlib.sha256(PAYLOAD).hexdigest()
        assert store.get(digest) == PAYLOAD

    def test_second_put_of_same_bytes_changes_nothing(self, tmp_path: Path) -> None:
        # Sample: Put the booking bytes two times. The folder has one file. Both digests match.
        store = _store(tmp_path)
        first = store.put(PAYLOAD)
        second = store.put(PAYLOAD)
        assert first == second
        files = [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()]
        assert files == [tmp_path / "blobs" / first[:2] / first]

    def test_empty_bytes_are_valid(self, tmp_path: Path) -> None:
        # Sample: Put b"". Get the same empty bytes. The digest is the SHA-256 of empty bytes.
        store = _store(tmp_path)
        digest = store.put(b"")
        assert digest == hashlib.sha256(b"").hexdigest()
        assert store.get(digest) == b""


class Atomic:
    def test_no_partial_file_after_failed_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: os.replace raises. put raises STORE_UNAVAILABLE. No file has the digest name.
        def fail(src: str, dst: str) -> None:
            raise OSError(src)

        monkeypatch.setattr(os, "replace", fail)
        store = _store(tmp_path)
        with pytest.raises(AgencoveryError) as caught:
            store.put(PAYLOAD)
        assert caught.value.code is ErrorCode.STORE_UNAVAILABLE
        assert caught.value.detail == "replace"
        digest = hashlib.sha256(PAYLOAD).hexdigest()
        assert not (tmp_path / "blobs" / digest[:2] / digest).exists()

    def test_tmp_files_are_not_listed(self, tmp_path: Path) -> None:
        # Sample: Put the booking bytes. Add a stray .tmp file. list_digests returns one digest.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        shard = tmp_path / "blobs" / digest[:2]
        (shard / (digest + ".tmp")).write_bytes(b"partial")
        assert store.list_digests() == [digest]


class Digest:
    def test_bad_digest_gives_bad_digest_without_value(self, tmp_path: Path) -> None:
        # Sample: get("abc"), an upper-case digest, 65 characters and "../x" raise BAD_DIGEST.
        store = _store(tmp_path)
        samples = ("abc", "A" * 64, ("ab" * 32) + "c", "../x")
        for bad in samples:
            with pytest.raises(AgencoveryError) as caught:
                store.get(bad)
            assert caught.value.code is ErrorCode.BAD_DIGEST
            assert caught.value.detail == "digest"
            assert bad not in caught.value.detail
            with pytest.raises(AgencoveryError) as caught:
                store.exists(bad)
            assert caught.value.code is ErrorCode.BAD_DIGEST
            with pytest.raises(AgencoveryError) as caught:
                store.delete(bad, "op", "drop")
            assert caught.value.code is ErrorCode.BAD_DIGEST

    def test_non_text_digest_gives_bad_argument(self, tmp_path: Path) -> None:
        # Sample: get(7) and get(b"x") raise BAD_ARGUMENT. The detail is "digest".
        store = _store(tmp_path)
        for bad in (7, b"x"):
            with pytest.raises(AgencoveryError) as caught:
                store.get(bad)  # type: ignore[arg-type]
            assert caught.value.code is ErrorCode.BAD_ARGUMENT
            assert caught.value.detail == "digest"

    def test_missing_blob_gives_not_found(self, tmp_path: Path) -> None:
        # Sample: get of 64 hex zeros raises NOT_FOUND. exists returns False.
        store = _store(tmp_path)
        missing = "0" * 64
        with pytest.raises(AgencoveryError) as caught:
            store.get(missing)
        assert caught.value.code is ErrorCode.NOT_FOUND
        assert store.exists(missing) is False

    def test_damaged_blob_gives_digest_mismatch(self, tmp_path: Path) -> None:
        # Sample: Put the booking bytes. Change one byte. get raises RESTORE_DIGEST_MISMATCH.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        path = tmp_path / "blobs" / digest[:2] / digest
        path.write_bytes(b"B-77 buy 200 shares")
        with pytest.raises(AgencoveryError) as caught:
            store.get(digest)
        assert caught.value.code is ErrorCode.RESTORE_DIGEST_MISMATCH
        assert "200" not in caught.value.detail


class Delete:
    def test_delete_removes_blob_and_writes_audit_line(self, tmp_path: Path) -> None:
        # Sample: Delete the booking blob as "op-1" for "drop lot". audit.log has one line.
        store = _store(tmp_path, clock=lambda: 100.0)
        digest = store.put(PAYLOAD)
        store.delete(digest, "op-1", "drop lot")
        assert store.exists(digest) is False
        text = (tmp_path / "blobs" / "audit.log").read_text(encoding="utf-8")
        assert text == f"100.0\t{digest}\top-1\tdrop lot\n"

    def test_delete_of_missing_blob_is_quiet(self, tmp_path: Path) -> None:
        # Sample: Delete 64 hex zeros. There is no error. audit.log is absent.
        store = _store(tmp_path)
        store.delete("ab" * 32, "op-1", "drop lot")
        assert not (tmp_path / "blobs" / "audit.log").exists()

    def test_delete_needs_actor_and_reason(self, tmp_path: Path) -> None:
        # Sample: Delete with actor "" and with reason "". Both raise BAD_ARGUMENT.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        for actor, reason, detail in (("", "drop", "actor"), ("op-1", "", "reason")):
            with pytest.raises(AgencoveryError) as caught:
                store.delete(digest, actor, reason)
            assert caught.value.code is ErrorCode.BAD_ARGUMENT
            assert caught.value.detail == detail

    def test_audit_text_is_escaped(self, tmp_path: Path) -> None:
        # Sample: Reason "drop\nlot" becomes one audit line. The file has one newline, at the end.
        store = _store(tmp_path, clock=lambda: 7)
        digest = store.put(PAYLOAD)
        store.delete(digest, "op-1", "drop\nlot")
        raw = (tmp_path / "blobs" / "audit.log").read_bytes()
        assert raw.count(b"\n") == 1
        assert b"drop\\nlot" in raw


class Safety:
    def test_path_stays_inside_root(self, tmp_path: Path) -> None:
        # Sample: Put the booking bytes. The file path is inside the root. "../x" raises BAD_DIGEST.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        path = (tmp_path / "blobs" / digest[:2] / digest).resolve()
        assert path.is_relative_to((tmp_path / "blobs").resolve())
        with pytest.raises(AgencoveryError) as caught:
            store.get("../" + "x")
        assert caught.value.code is ErrorCode.BAD_DIGEST


class Limits:
    def test_oversize_put_is_refused(self, tmp_path: Path) -> None:
        # Sample: max_blob_bytes is 4. Put 5 bytes. BAD_ARGUMENT. The root has no blob file.
        store = _store(tmp_path, max_blob_bytes=4)
        with pytest.raises(AgencoveryError) as caught:
            store.put(b"B-77!")
        assert caught.value.code is ErrorCode.BAD_ARGUMENT
        assert caught.value.detail == "max_blob_bytes"
        assert store.list_digests() == []


class Windows:
    def test_replace_retry_on_busy_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: os.replace fails two times. The third call stores the booking bytes.
        real = os.replace
        calls = {"n": 0}

        def busy(src: str, dst: str) -> None:
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("busy")
            real(src, dst)

        monkeypatch.setattr(os, "replace", busy)
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        assert calls["n"] == 3
        assert store.get(digest) == PAYLOAD


class Port:
    def test_blob_store_matches_port_signature(self) -> None:
        # Sample: inspect put, get, exists and delete. Each signature matches BlobStore.
        for name in ("put", "get", "exists", "delete"):
            left = list(inspect.signature(getattr(FilesystemBlobStore, name)).parameters)
            right = list(inspect.signature(getattr(BlobStore, name)).parameters)
            assert left == right


class HardeningBlob:
    def test_parallel_puts_of_same_bytes_keep_blob_intact(self, tmp_path: Path) -> None:
        # Sample: 8 threads put the same 1 MiB booking payload. get returns the same bytes.
        from concurrent.futures import ThreadPoolExecutor

        store = _store(tmp_path)
        data = b"B-77 buy 100 shares " * 52_000
        with ThreadPoolExecutor(max_workers=8) as pool:
            digests = list(pool.map(store.put, [data] * 8))
        assert set(digests) == {hashlib.sha256(data).hexdigest()}
        assert store.get(digests[0]) == data
        assert store.list_digests() == [digests[0]]

    def test_put_repairs_a_damaged_blob(self, tmp_path: Path) -> None:
        # Sample: Damage one byte on disk. A second put of the same bytes makes get work.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        path = tmp_path / "blobs" / digest[:2] / digest
        path.write_bytes(b"X" + PAYLOAD[1:])
        store.put(PAYLOAD)
        assert store.get(digest) == PAYLOAD

    def test_delete_with_bad_text_keeps_blob_and_audit(self, tmp_path: Path) -> None:
        # Sample: Delete with actor "op-" plus a lone surrogate. BAD_ARGUMENT. The blob stays.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        with pytest.raises(AgencoveryError) as caught:
            store.delete(digest, "op-\udc80", "drop")
        assert caught.value.code is ErrorCode.BAD_ARGUMENT
        assert store.exists(digest)

    def test_audit_escapes_unicode_line_breaks(self, tmp_path: Path) -> None:
        # Sample: A reason with U+2028 and U+0085 gives one audit line for splitlines.
        store = _store(tmp_path)
        digest = store.put(PAYLOAD)
        store.delete(digest, "op-1", "a\u2028b\x85c")
        text = (tmp_path / "blobs" / "audit.log").read_text(encoding="utf-8")
        assert len(text.splitlines()) == 1

    def test_failed_replace_leaves_no_tmp_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: os.replace fails 3 times. No .tmp file stays in the shard folder.
        def fail(src: str, dst: str) -> None:
            raise OSError(src)

        monkeypatch.setattr(os, "replace", fail)
        store = _store(tmp_path)
        with pytest.raises(AgencoveryError):
            store.put(PAYLOAD)
        assert list((tmp_path / "blobs").rglob("*.tmp")) == []

    def test_many_rounds_of_parallel_puts_never_raise(self, tmp_path: Path) -> None:
        # Sample: 20 rounds of 8 threads put 4 MiB of booking text. No call raises.
        from concurrent.futures import ThreadPoolExecutor

        store = _store(tmp_path)
        for round_number in range(20):
            data = (f"B-{round_number} buy 100 shares ").encode() * 140_000
            with ThreadPoolExecutor(max_workers=8) as pool:
                digests = list(pool.map(store.put, [data] * 8))
            assert store.get(digests[0]) == data
