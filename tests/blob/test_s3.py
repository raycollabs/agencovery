import hashlib
from pathlib import Path

import pytest
from tests.blob.blob_contract import PAYLOAD, check_blob_contract
from tests.blob.fake_s3 import FakeS3Client

from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.blob.s3 import S3BlobStore
from agencovery.model.errors import AgencoveryError, ErrorCode


class S3BlobTests:
    def test_put_get_delete_pass_blob_contract(self, tmp_path: Path) -> None:
        # Sample: Run the shared contract on the S3 store and on the folder store. Both pass.
        check_blob_contract(S3BlobStore(FakeS3Client(), "agc-blobs", prefix="T-ACME/"))
        check_blob_contract(FilesystemBlobStore(tmp_path / "blobs"))

    def test_damaged_object_gives_digest_mismatch(self) -> None:
        # Sample: Change one stored byte of B-77. Get gives RESTORE_DIGEST_MISMATCH.
        client = FakeS3Client()
        store = S3BlobStore(client, "agc-blobs")
        digest = store.put(PAYLOAD)
        key = ("agc-blobs", f"blobs/{digest[:2]}/{digest}")
        client.objects[key] = b"B-77 buy 900 shares"
        with pytest.raises(AgencoveryError) as caught:
            store.get(digest)
        assert caught.value.code is ErrorCode.RESTORE_DIGEST_MISMATCH

    def test_delete_writes_one_escaped_audit_object(self) -> None:
        # Sample: Delete B-77 with a reason of two lines. One audit object holds one line.
        client = FakeS3Client()
        store = S3BlobStore(client, "agc-blobs", clock=lambda: 1000.0)
        digest = store.put(PAYLOAD)
        store.delete(digest, "op-1", "drop\nnow")
        audit = [v for (_, k), v in client.objects.items() if "audit/" in k]
        assert audit == [f"1000.0\t{digest}\top-1\tdrop\\nnow\n".encode()]

    def test_service_error_gives_store_unavailable_without_value(self) -> None:
        # Sample: The service answers AccessDenied. Get gives STORE_UNAVAILABLE and detail "get".
        client = FakeS3Client()
        store = S3BlobStore(client, "agc-blobs")
        client.fail_with = "AccessDenied"
        with pytest.raises(AgencoveryError) as caught:
            store.get(hashlib.sha256(PAYLOAD).hexdigest())
        assert caught.value.code is ErrorCode.STORE_UNAVAILABLE
        assert caught.value.detail == "get"

    def test_oversize_put_is_refused(self) -> None:
        # Sample: Set the limit to 4 bytes. Put 5 bytes. The code is BAD_ARGUMENT.
        store = S3BlobStore(FakeS3Client(), "agc-blobs", max_blob_bytes=4)
        with pytest.raises(AgencoveryError) as caught:
            store.put(b"12345")
        assert caught.value.code is ErrorCode.BAD_ARGUMENT
