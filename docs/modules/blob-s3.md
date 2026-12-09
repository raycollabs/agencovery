# Module: blob.s3

Status: new module. The class is `blob.s3:S3BlobStore`. The port `ports.others:BlobStore` stays unchanged.

## Behavior

1. The constructor takes a client by injection, a bucket name, and an optional key prefix. The core imports no S3 library.
2. `put(data)` writes the bytes to the key `<prefix>blobs/<first 2 hex characters>/<digest>`. It returns the SHA-256 digest. A second `put` of the same bytes writes the same object.
3. `get(digest)` refuses a bad digest with `BAD_DIGEST` and a non-text digest with `BAD_ARGUMENT`. A missing object gives `NOT_FOUND`. Other client errors give `STORE_UNAVAILABLE`. A different hash gives `RESTORE_DIGEST_MISMATCH`.
4. `exists(digest)` uses a head request. It does not read the bytes.
5. `delete(digest, actor, reason)` refuses an empty actor or reason with `BAD_ARGUMENT`. A missing blob returns with no change. A real delete first writes one audit object `<prefix>audit/<time>-<digest>.log`. It then removes the blob.
6. `max_blob_bytes` defaults to 256 MiB. A larger `put` gives `BAD_ARGUMENT`.
7. Error details hold only the argument name or the operation name. They hold no bytes.

## Client contract

The client has the methods `put_object`, `get_object`, `head_object`, and `delete_object`. They use the boto3 keyword arguments `Bucket`, `Key`, and `Body`. `get_object` returns a dict with a `Body` that has `read()`. A missing key raises an error whose `response["Error"]["Code"]` is `NoSuchKey`, `NotFound`, or `404`.

## Optional extra

The extra `s3` lists `boto3>=1.34`. The licence of boto3 is Apache-2.0. This matches the licence of the project. The core does not import boto3. This task did not install it.

## Tests

| Class | Function | Goal |
|---|---|---|
| S3BlobTests | test_put_get_delete_pass_blob_contract | The S3 store and the folder store pass the shared contract. |
| S3BlobTests | test_damaged_object_gives_digest_mismatch | A changed stored byte gives `RESTORE_DIGEST_MISMATCH`. |
| S3BlobTests | test_delete_writes_one_escaped_audit_object | A real delete writes one escaped audit line. |
| S3BlobTests | test_service_error_gives_store_unavailable_without_value | A service error gives `STORE_UNAVAILABLE`. |
| S3BlobTests | test_oversize_put_is_refused | A put above the limit gives `BAD_ARGUMENT`. |

## Sample walkthroughs

1. `test_put_get_delete_pass_blob_contract`: Open bucket `agc-blobs` with prefix `T-ACME/` on the fake client. Put `B-77 buy 100 shares`. Get the same bytes. Delete as `op-1`. Get gives `NOT_FOUND`. The folder store passes the same steps.
2. `test_damaged_object_gives_digest_mismatch`: Put the B-77 bytes. Change the stored object to `B-77 buy 900 shares`. Get gives `RESTORE_DIGEST_MISMATCH`.
3. `test_delete_writes_one_escaped_audit_object`: Put the B-77 bytes. Delete with reason `drop` and a new line and `now`. The fake holds one audit object with one line.
4. `test_service_error_gives_store_unavailable_without_value`: Make the fake answer `AccessDenied`. Get gives `STORE_UNAVAILABLE` with detail `get`.
5. `test_oversize_put_is_refused`: Set the limit to 4 bytes. Put 5 bytes. The code is `BAD_ARGUMENT`.
