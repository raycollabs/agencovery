# Module: snapshot.tar

Status: the `Snapshotter` port is not frozen. This module adds `expected_workspace_digest` on the concrete class only.

## Behavior

1. `TarSnapshotter.save(path)` returns `(blob_digest, workspace_digest)`.
2. The blob is an uncompressed ustar archive. Entries are sorted by relative path. `mtime`, `uid` and `gid` are 0. The user and group names are empty.
3. A file mode in the archive is `0o644`. A file with the user execute bit uses `0o755`. A directory uses `0o755`.
4. `save` stores the tar through `BlobStore.put`. The blob digest is the text that `put` returns.
5. `restore(blob_digest, target)` writes a temporary folder beside the target. It moves that folder onto the target after the checks pass. A failed restore deletes the temporary folder and leaves the target as it was.
6. `expected_workspace_digest` is a keyword of `TarSnapshotter.restore` only. It is not on the port. A different digest raises `RESTORE_DIGEST_MISMATCH`.
7. A digest that `BlobStore.exists` rejects raises `SNAPSHOT_MISSING`.
8. The default skip list is empty. A skip item is a relative path. That path and its children are left out of the save. Restore does not apply the skip list.
9. There is no default skip for `.git` or `node_modules`.

## Limits

1. `max_files` default is 10000. The count is files plus directories under the root. The root itself is not counted.
2. `max_bytes` default is 67108864 (64 MiB). Save counts file bytes. Restore counts the blob length and the declared member sizes.
3. A count or a size above the limit raises `SNAPSHOT_PATH_INVALID`. The detail is `file count` or `total size`.
4. The port `get` returns bytes. This module checks the blob length before it reads members. A store that can stream is UNVERIFIED.

## Refusals

1. Save refuses a symbolic link, a hard link, a device, a socket and a pipe. The code is `SNAPSHOT_PATH_INVALID`.
2. Restore refuses `..`, an absolute path, a drive letter (`:`), a link and a device. It writes no file outside the target.
3. An error detail holds no file content. It may hold a relative path of at most 200 characters. A NUL in that path is removed.

## Workspace digest layout

The digest is the SHA-256 hex of one frame.

1. Four bytes `AGW1`.
2. A 4-byte big-endian count of records.
3. Each record, in sorted path order:
   1. A 4-byte big-endian length of the UTF-8 path.
   2. The path bytes. The separator is `/`.
   3. A 4-byte big-endian mode (`0o644`, `0o755` for an executable file, or `0o755` for a directory).
   4. An 8-byte big-endian size.
   5. 32 raw SHA-256 bytes of the file content. A directory hashes empty bytes.

An empty folder has count 0. Its frame is `AGW1` plus four zero bytes. Two different record lists do not share a frame.

## Name rules

Save and restore refuse a name with a colon, a trailing dot or space, a Windows device name (CON, PRN, AUX, NUL, COM1 to COM9, LPT1 to LPT9) and two names that differ only in case. Source for the device names: https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file A valid POSIX name with a colon is also refused. Sample: member "a:b" gives SNAPSHOT_PATH_INVALID.
