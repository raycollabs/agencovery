from __future__ import annotations

import io
from typing import Any


class FakeS3Error(Exception):
    def __init__(self, code: str) -> None:
        # Sample: Make an error with code "NoSuchKey". The response holds that code.
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3Client:
    def __init__(self) -> None:
        # Sample: Make a client. It holds no object. Put "k". The client holds one object.
        self.objects: dict[tuple[str, str], bytes] = {}
        self.fail_with: str | None = None

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise FakeS3Error(self.fail_with)

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self._maybe_fail()
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = bytes(kwargs["Body"])
        return {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self._maybe_fail()
        key = (kwargs["Bucket"], kwargs["Key"])
        if key not in self.objects:
            raise FakeS3Error("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[key])}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        self._maybe_fail()
        if (kwargs["Bucket"], kwargs["Key"]) not in self.objects:
            raise FakeS3Error("404")
        return {}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self._maybe_fail()
        self.objects.pop((kwargs["Bucket"], kwargs["Key"]), None)
        return {}
