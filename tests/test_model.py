from __future__ import annotations

import pytest

from agencovery.model import AgencoveryError, ErrorCode, require_digest


class TestModel:
    def test_error_codes_match_plan_list(self) -> None:
        # Sample: Read ErrorCode names. FLOAT_IN_HASHED_BODY is there. FLOAT_REFUSED is not.
        names = {code.name for code in ErrorCode}
        wanted = {
            "FLOAT_IN_HASHED_BODY",
            "PERMISSION_DENIED",
            "NOT_FOUND",
            "SNAPSHOT_PATH_INVALID",
            "SCHEMA_VERSION_UNKNOWN",
        }
        old = {"FLOAT_REFUSED", "NOT_ALLOWED", "PAYLOAD_NOT_FOUND"}
        assert wanted <= names
        assert not old & names

    def test_digest_with_trailing_newline_refused(self) -> None:
        # Sample: Check 64 "a" characters and a newline. Get BAD_DIGEST.
        with pytest.raises(AgencoveryError) as caught:
            require_digest("a" * 64 + "\n")
        assert caught.value.code == ErrorCode.BAD_DIGEST
