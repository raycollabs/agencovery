from __future__ import annotations

import hashlib

import pytest

from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.ports.others import BlobStore

PAYLOAD = b"B-77 buy 100 shares"


def check_blob_contract(store: BlobStore) -> None:
    # Sample: Put the B-77 bytes. Get them. Delete them. Get gives NOT_FOUND.
    digest = store.put(PAYLOAD)
    assert digest == hashlib.sha256(PAYLOAD).hexdigest()
    assert store.put(PAYLOAD) == digest
    assert store.get(digest) == PAYLOAD
    assert store.exists(digest) is True
    assert store.put(b"") == hashlib.sha256(b"").hexdigest()
    for bad in ("abc", "A" * 64, "../x"):
        with pytest.raises(AgencoveryError) as bad_digest:
            store.get(bad)
        assert bad_digest.value.code is ErrorCode.BAD_DIGEST
        assert bad_digest.value.detail == "digest"
    with pytest.raises(AgencoveryError) as not_text:
        store.get(7)  # type: ignore[arg-type]
    assert not_text.value.code is ErrorCode.BAD_ARGUMENT
    with pytest.raises(AgencoveryError) as no_actor:
        store.delete(digest, "", "drop")
    assert no_actor.value.code is ErrorCode.BAD_ARGUMENT
    store.delete("0" * 64, "op-1", "drop")
    store.delete(digest, "op-1", "drop")
    assert store.exists(digest) is False
    with pytest.raises(AgencoveryError) as missing:
        store.get(digest)
    assert missing.value.code is ErrorCode.NOT_FOUND
