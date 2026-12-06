import hashlib


class MemoryBlob:
    def __init__(self) -> None:
        # Sample: Put b"B-77". exists returns True for the SHA-256 hex of those bytes.
        self.data: dict[str, bytes] = {}

    def put(self, data: bytes) -> str:
        # Sample: Put b"B-77" twice. Both calls return the same digest. One copy is stored.
        digest = hashlib.sha256(data).hexdigest()
        self.data[digest] = data
        return digest

    def get(self, digest: str) -> bytes:
        # Sample: Get a stored digest. The bytes are the bytes that were put.
        return self.data[digest]

    def exists(self, digest: str) -> bool:
        # Sample: exists("a" * 64) is False on an empty store.
        return digest in self.data

    def delete(self, digest: str, actor: str, reason: str) -> None:
        # Sample: Delete a stored digest. exists returns False.
        self.data.pop(digest, None)
