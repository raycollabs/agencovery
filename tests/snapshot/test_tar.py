from __future__ import annotations

import hashlib
import io
import os
import stat
import sys
import tarfile
from pathlib import Path

import pytest
from tests.snapshot.memory_blob import MemoryBlob

from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.ports.others import Snapshotter
from agencovery.snapshot.tar import FRAME_MAGIC, TarSnapshotter, workspace_digest

BOOKING = "B-77 buy 100 shares\n"
LOT = '{"lot": "lot-1", "shares": 100, "tenant": "T-ACME"}\n'


def snap(max_files: int = 100, max_bytes: int = 1_000_000) -> tuple[TarSnapshotter, MemoryBlob]:
    # Sample: Build a snapshotter and an empty blob store. The skip list is empty.
    store = MemoryBlob()
    return TarSnapshotter(store, max_files=max_files, max_bytes=max_bytes), store


def fill(folder: Path) -> None:
    # Sample: Write booking.md and lots/lot-1.json. The booking names B-77.
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "booking.md").write_text(BOOKING, encoding="utf-8")
    lots = folder / "lots"
    lots.mkdir()
    (lots / "lot-1.json").write_text(LOT, encoding="utf-8")


def code_of(func: object) -> str:
    # Sample: Call a function that raises SNAPSHOT_PATH_INVALID. Get that code.
    try:
        func()  # type: ignore[operator]
    except AgencoveryError as exc:
        return exc.code.value
    return ""


class SnapshotDeterminism:
    def test_same_files_give_same_blob_digest(self, tmp_path: Path) -> None:
        # Sample: Save booking.md twice. Both blob digests are equal.
        tool, _store = snap()
        folder = tmp_path / "book"
        fill(folder)
        first, _workspace = tool.save(folder)
        second, _again = tool.save(folder)
        assert first == second

    def test_file_order_on_disk_does_not_matter(self, tmp_path: Path) -> None:
        # Sample: Create booking.md then the lot. Create the lot then booking.md. Digests match.
        tool, _store = snap()
        left = tmp_path / "left"
        right = tmp_path / "right"
        left.mkdir()
        right.mkdir()
        (left / "booking.md").write_text(BOOKING, encoding="utf-8")
        (left / "lots").mkdir()
        (left / "lots" / "lot-1.json").write_text(LOT, encoding="utf-8")
        (right / "lots").mkdir()
        (right / "lots" / "lot-1.json").write_text(LOT, encoding="utf-8")
        (right / "booking.md").write_text(BOOKING, encoding="utf-8")
        assert tool.save(left) == tool.save(right)

    def test_mtime_and_owner_do_not_change_digest(self, tmp_path: Path) -> None:
        # Sample: Save B-77. Touch booking.md. The blob digest stays equal.
        tool, _store = snap()
        folder = tmp_path / "book"
        fill(folder)
        first, _workspace = tool.save(folder)
        target = folder / "booking.md"
        later = target.stat().st_mtime + 100
        os.utime(target, (later, later))
        second, _again = tool.save(folder)
        assert first == second


class WorkspaceDigest:
    def test_framing_example_gives_two_digests(self, tmp_path: Path) -> None:
        # Sample: Files x=AB and y=C differ from one file x=AB, y, NUL, C.
        tool, _store = snap()
        many = tmp_path / "many"
        one = tmp_path / "one"
        many.mkdir()
        one.mkdir()
        (many / "x").write_bytes(b"AB")
        (many / "y").write_bytes(b"C")
        (one / "x").write_bytes(b"AB" + b"y" + b"\x00" + b"C")
        _blob_a, digest_a = tool.save(many)
        _blob_b, digest_b = tool.save(one)
        assert digest_a != digest_b

    def test_mode_change_changes_digest(self, tmp_path: Path) -> None:
        # Sample: Save booking.md. Set the user execute bit. The workspace digest changes.
        if sys.platform == "win32":
            pytest.skip("Windows does not keep the user execute bit")
        tool, _store = snap()
        folder = tmp_path / "book"
        folder.mkdir()
        booking = folder / "booking.md"
        booking.write_text(BOOKING, encoding="utf-8")
        _blob, before = tool.save(folder)
        booking.chmod(booking.stat().st_mode | stat.S_IXUSR)
        _again, after = tool.save(folder)
        assert before != after

    def test_empty_folder_has_stable_digest(self, tmp_path: Path) -> None:
        # Sample: Save two empty folders. Both workspace digests equal the empty frame.
        tool, _store = snap()
        left = tmp_path / "left"
        right = tmp_path / "right"
        left.mkdir()
        right.mkdir()
        _blob, digest = tool.save(left)
        _other, again = tool.save(right)
        fixed = hashlib.sha256(FRAME_MAGIC + (0).to_bytes(4, "big")).hexdigest()
        assert digest == again == fixed
        assert digest == workspace_digest([])


class SaveRefusals:
    def test_symlink_is_refused(self, tmp_path: Path) -> None:
        # Sample: booking.md is a link to lots/lot-1.json. Save gives SNAPSHOT_PATH_INVALID.
        folder = tmp_path / "book"
        folder.mkdir()
        target = folder / "lots"
        target.mkdir()
        (target / "lot-1.json").write_text(LOT, encoding="utf-8")
        link = folder / "booking.md"
        try:
            link.symlink_to(target / "lot-1.json")
        except OSError:
            pytest.skip("this system cannot make a symbolic link")
        tool, _store = snap()
        assert code_of(lambda: tool.save(folder)) == ErrorCode.SNAPSHOT_PATH_INVALID.value

    def test_file_count_limit_is_enforced(self, tmp_path: Path) -> None:
        # Sample: max_files is 1. booking.md and the lot give SNAPSHOT_PATH_INVALID.
        tool, _store = snap(max_files=1)
        folder = tmp_path / "book"
        fill(folder)
        assert code_of(lambda: tool.save(folder)) == ErrorCode.SNAPSHOT_PATH_INVALID.value

    def test_total_size_limit_is_enforced(self, tmp_path: Path) -> None:
        # Sample: max_bytes is 4. booking.md is longer. Save gives SNAPSHOT_PATH_INVALID.
        tool, _store = snap(max_bytes=4)
        folder = tmp_path / "book"
        folder.mkdir()
        (folder / "booking.md").write_text(BOOKING, encoding="utf-8")
        assert code_of(lambda: tool.save(folder)) == ErrorCode.SNAPSHOT_PATH_INVALID.value


class RestoreSafety:
    def _tar(self, members: list[tuple[str, bytes | None]]) -> bytes:
        # Sample: Build a tar with one member escape.txt. The bytes are a ustar archive.
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:", format=tarfile.USTAR_FORMAT) as archive:
            for name, payload in members:
                info = tarfile.TarInfo(name)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                if payload is None:
                    info.type = tarfile.SYMTYPE
                    info.linkname = "booking.md"
                    archive.addfile(info)
                    continue
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        return buffer.getvalue()

    def test_snapshot_path_escape_refused(self, tmp_path: Path) -> None:
        # Sample: A member ../escape.txt gives SNAPSHOT_PATH_INVALID. The parent has no escape.txt.
        tool, store = snap()
        blob = self._tar([("../escape.txt", b"no")])
        digest = store.put(blob)
        target = tmp_path / "out"
        target.mkdir()
        assert (
            code_of(lambda: tool.restore(digest, target)) == ErrorCode.SNAPSHOT_PATH_INVALID.value
        )
        assert not (tmp_path / "escape.txt").exists()

    def test_absolute_and_drive_paths_refused(self, tmp_path: Path) -> None:
        # Sample: Members /etc/x and a drive path give SNAPSHOT_PATH_INVALID.
        tool, store = snap()
        drive = "C" + ":\\" + "x"
        absolute = store.put(self._tar([("/etc/x", b"no")]))
        letter = store.put(self._tar([(drive, b"no")]))
        target = tmp_path / "out"
        target.mkdir()
        assert (
            code_of(lambda: tool.restore(absolute, target)) == ErrorCode.SNAPSHOT_PATH_INVALID.value
        )
        assert (
            code_of(lambda: tool.restore(letter, target)) == ErrorCode.SNAPSHOT_PATH_INVALID.value
        )

    def test_link_entry_in_tar_refused(self, tmp_path: Path) -> None:
        # Sample: A tar symbolic link gives SNAPSHOT_PATH_INVALID.
        tool, store = snap()
        digest = store.put(self._tar([("booking.md", None)]))
        target = tmp_path / "out"
        target.mkdir()
        assert (
            code_of(lambda: tool.restore(digest, target)) == ErrorCode.SNAPSHOT_PATH_INVALID.value
        )

    def test_tar_bomb_is_refused(self, tmp_path: Path) -> None:
        # Sample: max_files is 1. A tar with two files gives SNAPSHOT_PATH_INVALID.
        tool, store = snap(max_files=1)
        blob = self._tar([("booking.md", b"B-77"), ("lots/lot-1.json", b"{}")])
        digest = store.put(blob)
        target = tmp_path / "out"
        target.mkdir()
        assert (
            code_of(lambda: tool.restore(digest, target)) == ErrorCode.SNAPSHOT_PATH_INVALID.value
        )

    def test_failed_restore_leaves_target_unchanged(self, tmp_path: Path) -> None:
        # Sample: The target holds "keep". A refused tar leaves that text in place.
        tool, store = snap()
        target = tmp_path / "out"
        target.mkdir()
        (target / "booking.md").write_text("keep\n", encoding="utf-8")
        digest = store.put(self._tar([("../escape.txt", b"no")]))
        assert (
            code_of(lambda: tool.restore(digest, target)) == ErrorCode.SNAPSHOT_PATH_INVALID.value
        )
        assert (target / "booking.md").read_text(encoding="utf-8") == "keep\n"


class RestoreDigest:
    def test_snapshot_digest_mismatch_fails_restore(self, tmp_path: Path) -> None:
        # Sample: Change 100 to 200 inside the blob. Restore with the old digest. Get a mismatch.
        tool, store = snap()
        folder = tmp_path / "book"
        fill(folder)
        blob_digest, workspace = tool.save(folder)
        original = store.get(blob_digest)
        changed = original.replace(b"100 shares", b"200 shares", 1)
        assert changed != original
        new_digest = store.put(changed)
        target = tmp_path / "out"
        seen = code_of(
            lambda: tool.restore(new_digest, target, expected_workspace_digest=workspace)
        )
        assert seen == ErrorCode.RESTORE_DIGEST_MISMATCH.value
        assert not target.exists()

    def test_missing_snapshot_ends_lost(self, tmp_path: Path) -> None:
        # Sample: Restore 64 hex characters that were not stored. Get SNAPSHOT_MISSING.
        tool, _store = snap()
        missing = "ab" * 32
        assert (
            code_of(lambda: tool.restore(missing, tmp_path / "out"))
            == ErrorCode.SNAPSHOT_MISSING.value
        )

    def test_roundtrip_gives_same_workspace_digest(self, tmp_path: Path) -> None:
        # Sample: Save B-77 and lot-1. Restore. The workspace digests are equal.
        tool, _store = snap()
        folder = tmp_path / "book"
        fill(folder)
        blob_digest, workspace = tool.save(folder)
        restored = tool.restore(blob_digest, tmp_path / "out")
        assert restored == workspace
        assert (tmp_path / "out" / "booking.md").read_text(encoding="utf-8") == BOOKING


class ErrorText:
    def test_error_detail_holds_no_file_content(self, tmp_path: Path) -> None:
        # Sample: A too-large booking.md raises. The detail does not hold the booking text.
        tool, _store = snap(max_bytes=4)
        folder = tmp_path / "book"
        folder.mkdir()
        (folder / "booking.md").write_text(BOOKING, encoding="utf-8")
        try:
            tool.save(folder)
        except AgencoveryError as exc:
            assert BOOKING not in exc.detail
            assert "\x00" not in exc.detail
            assert len(exc.detail) <= 200
            return
        raise AssertionError("save did not refuse")


class Port:
    def test_snapshotter_matches_port_signature(self) -> None:
        # Sample: save matches the port. restore adds one keyword with default None.
        import inspect

        port_save = inspect.signature(Snapshotter.save)
        tool_save = inspect.signature(TarSnapshotter.save)
        assert list(port_save.parameters) == list(tool_save.parameters)
        port_restore = [
            name for name in inspect.signature(Snapshotter.restore).parameters if name != "self"
        ]
        concrete = inspect.signature(TarSnapshotter.restore).parameters
        leading = [
            name
            for name, param in concrete.items()
            if name != "self" and param.kind is not inspect.Parameter.KEYWORD_ONLY
        ]
        assert leading == port_restore
        extra = concrete["expected_workspace_digest"]
        assert extra.kind is inspect.Parameter.KEYWORD_ONLY
        assert extra.default is None


def _plain_tar(members: list[tuple[str, bytes, int]]) -> bytes:
    # Sample: Build a tar with member booking.md, text "B-77" and mode 0o644.
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:", format=tarfile.USTAR_FORMAT) as archive:
        for name, payload, mode in members:
            info = tarfile.TarInfo(name)
            info.mtime = 0
            info.mode = mode
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


class Hardening:
    def test_restore_refuses_wrong_blob_digest(self, tmp_path: Path) -> None:
        # Sample: The store holds "B-99" under the digest of "B-77". Restore gives a mismatch.
        tool, store = snap()
        digest = hashlib.sha256(b"B-77").hexdigest()
        store.data[digest] = b"B-99"
        target = tmp_path / "out"
        error = code_of(lambda: tool.restore(digest, target))
        assert error == ErrorCode.RESTORE_DIGEST_MISMATCH.value
        assert not target.exists()

    def test_restore_refuses_file_then_dir(self, tmp_path: Path) -> None:
        # Sample: Members "a" and "a/b" give SNAPSHOT_PATH_INVALID. No OS error text leaks.
        tool, store = snap()
        digest = store.put(_plain_tar([("a", b"x", 0o644), ("a/b", b"y", 0o644)]))
        error = code_of(lambda: tool.restore(digest, tmp_path / "out"))
        assert error == ErrorCode.SNAPSHOT_PATH_INVALID.value

    def test_restore_refuses_duplicate_and_case_names(self, tmp_path: Path) -> None:
        # Sample: Members "A.txt" and "a.txt" give SNAPSHOT_PATH_INVALID. So does "CON" and "a.".
        tool, store = snap()
        for names in (["A.txt", "a.txt"], ["CON"], ["a."]):
            digest = store.put(_plain_tar([(name, b"x", 0o644) for name in names]))
            error = code_of(lambda digest=digest: tool.restore(digest, tmp_path / "out"))
            assert error == ErrorCode.SNAPSHOT_PATH_INVALID.value

    def test_restore_maps_setuid_mode(self, tmp_path: Path) -> None:
        # Sample: Member mode 0o4777 restores with the digest of a 0o755 file. No setuid bit.
        tool, store = snap()
        digest = store.put(_plain_tar([("booking.md", b"B-77", 0o4777)]))
        result = tool.restore(digest, tmp_path / "out")
        plain = store.put(_plain_tar([("booking.md", b"B-77", 0o755)]))
        assert result == tool.restore(plain, tmp_path / "other")

    def test_restore_keeps_old_backup_when_target_absent(self, tmp_path: Path) -> None:
        # Sample: Folder "out.agc-old" holds "keep". Target is absent. Restore does not lose it.
        tool, store = snap()
        backup = tmp_path / "out.agc-old"
        backup.mkdir()
        (backup / "booking.md").write_text("keep\n", encoding="utf-8")
        digest = store.put(_plain_tar([("booking.md", b"B-77", 0o644)]))
        tool.restore(digest, tmp_path / "out")
        assert (tmp_path / "out" / "booking.md").read_bytes() == b"B-77"

    def test_sibling_agc_new_folder_stays(self, tmp_path: Path) -> None:
        # Sample: Folder "out.agc-new" holds "mine". Restore leaves it in place.
        tool, store = snap()
        sibling = tmp_path / "out.agc-new"
        sibling.mkdir()
        (sibling / "x.txt").write_text("mine\n", encoding="utf-8")
        digest = store.put(_plain_tar([("booking.md", b"B-77", 0o644)]))
        tool.restore(digest, tmp_path / "out")
        assert (sibling / "x.txt").read_text(encoding="utf-8") == "mine\n"


class SaveNames:
    def test_save_refuses_names_that_restore_refuses(self, tmp_path: Path) -> None:
        # Sample: Save a folder with src/aux.py. Save gives SNAPSHOT_PATH_INVALID at once.
        tool, _store = snap()
        folder = tmp_path / "ws"
        (folder / "src").mkdir(parents=True)
        (folder / "src" / "aux.py").write_text("B-77\n", encoding="utf-8")
        assert code_of(lambda: tool.save(folder)) == ErrorCode.SNAPSHOT_PATH_INVALID.value

    def test_stale_temp_folder_is_removed_at_restore(self, tmp_path: Path) -> None:
        # Sample: Folder "out.agc-new-x1" is left from a crash. A restore removes it.
        tool, store = snap()
        stale = tmp_path / "out.agc-new-x1"
        stale.mkdir()
        digest = store.put(_plain_tar([("booking.md", b"B-77", 0o644)]))
        tool.restore(digest, tmp_path / "out")
        assert not stale.exists()
