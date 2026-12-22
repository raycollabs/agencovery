from enum import StrEnum, auto
from typing import Any


class ErrorCode(StrEnum):
    @staticmethod
    def _generate_next_value_(name: str, start: int, count: int, last_values: list[Any]) -> str:
        return name

    STORE_UNAVAILABLE = auto()
    STALE_GENERATION = auto()
    ILLEGAL_TRANSITION = auto()
    RECEIPT_WITHOUT_INTENT = auto()
    ALREADY_RECORDED = auto()
    OPEN_INTENT = auto()
    CHAIN_BROKEN = auto()
    RESUME_LIMIT = auto()
    RESTORE_DIGEST_MISMATCH = auto()
    SNAPSHOT_MISSING = auto()
    MODEL_CALL_UNKNOWN = auto()
    EFFECT_OUTCOME_UNKNOWN = auto()
    SEGMENT_DIVERGED = auto()
    SECRET_FINDING = auto()
    BUDGET_EXCEEDED = auto()
    WORKER_ERROR = auto()
    RUN_NOT_FOUND = auto()
    RUN_NOT_ENDED = auto()
    PERMISSION_DENIED = auto()
    FLOAT_IN_HASHED_BODY = auto()
    BAD_DIGEST = auto()
    BAD_ARGUMENT = auto()
    BODY_TOO_LARGE = auto()
    NOT_FOUND = auto()
    PAYLOAD_PURGED = auto()
    SNAPSHOT_PATH_INVALID = auto()
    SCHEMA_VERSION_UNKNOWN = auto()
    RECOVERY_OFF = auto()
    OPERATOR_STOP = auto()
    LEASE_EXPIRED = auto()
    BLOB_NOT_FOUND = auto()
    UNKNOWN_ADAPTER = auto()
    CACHE_KEY_COLLISION = auto()
    ARCHIVE_DIGEST_MISMATCH = auto()
    STALE_DECISION = auto()
    REPLAY_DIVERGED = auto()
    RUN_NOT_RECOVERABLE = auto()
    TENANT_SCOPE_REQUIRED = auto()
    TENANT_MISMATCH = auto()
    UNSAFE_PAYLOAD = auto()
    REDACTION_FAILED = auto()
    OPERATION_CONFLICT = auto()
    DISPATCH_CANCELLED = auto()
    ANCHOR_MISSING = auto()
    ANCHOR_MISMATCH = auto()
    ANCHOR_ROLLBACK = auto()
    ANCHOR_STALE = auto()


class AgencoveryError(Exception):
    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        # Sample: Raise STALE_GENERATION with detail "R-1". Read str(error). Get code and detail.
        self.code = code
        self.detail = detail
        super().__init__(f"{code.value}: {detail}" if detail else code.value)


class DefiniteFailure(Exception):
    # Sample: The broker returns a 4xx refusal. Raise this. Receipt ERROR. A retry is allowed.
    pass
