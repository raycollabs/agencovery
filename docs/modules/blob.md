# Module: blob.filesystem

Status: isolated module. The class is `blob.filesystem:FilesystemBlobStore`. The port `ports.others:BlobStore` stays unchanged.

## Behavior

1. `put(data)` stores bytes and returns the SHA-256 digest. The digest is 64 lower-case hex characters. A second `put` of the same bytes returns the same digest and writes no second file.
2. The layout is `<root>/<first 2 hex characters>/<digest>`. The constructor makes the root folder.
3. The write goes to a file with the suffix `.tmp` in the same folder. The store flushes, calls `fsync`, then `os.replace`. A crash leaves no partial file under a digest name. A `.tmp` file is not a blob.
4. `get(digest)` refuses a digest that is not 64 lower-case hex characters. The code is `BAD_DIGEST`. The detail is the argument name `digest`. It does not contain the value.
5. A missing blob gives `NOT_FOUND`. The store reads the bytes and checks the SHA-256. A different hash gives `RESTORE_DIGEST_MISMATCH`. The store does not return the damaged bytes.
6. `exists(digest)` uses the same digest check. It returns a bool. It does not read the bytes.
7. A digest that is not text (`int`, `bytes`) gives `BAD_ARGUMENT`.
8. `delete(digest, actor, reason)` refuses an empty actor or an empty reason with `BAD_ARGUMENT`. A missing blob returns with no change and no audit line.
9. A real delete appends one line to `<root>/audit.log`. The line holds the injected clock value, the digest, the actor and the reason. Newlines in the actor and the reason become the two characters `\` and `n`. The file is append-only.
10. The path is built from a checked digest. The resolved path must stay inside the root.
11. `os.replace` retries 3 times. The wait is 0.05 seconds. After the third failure the code is `STORE_UNAVAILABLE`. The detail is `replace`. This covers a Windows file that another process holds open.
12. `max_blob_bytes` defaults to 256 MiB (`268435456`). A larger `put` gives `BAD_ARGUMENT`.
13. `list_digests()` is on this class. It is not on the port. It returns a sorted list. It ignores `.tmp` files and `audit.log`.
14. `clock` is a callable that returns epoch seconds. The default is `time.time`.
15. No error detail holds blob bytes.

## Planned (not in the code)

The sweep that deletes unreferenced blobs is not in this module.
