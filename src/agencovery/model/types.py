from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from agencovery.model.errors import ErrorCode
from agencovery.model.states import RunState


class EffectClass(StrEnum):
    MODEL_CALL = "MODEL_CALL"
    PURE_READ = "PURE_READ"
    LOCAL_WRITE = "LOCAL_WRITE"
    EXTERNAL_IDEMPOTENT = "EXTERNAL_IDEMPOTENT"
    EXTERNAL_UNSAFE = "EXTERNAL_UNSAFE"
    A2A_CALL = "A2A_CALL"


class EffectState(StrEnum):
    INTENT = "INTENT"
    RECEIPTED = "RECEIPTED"
    RESOLVED = "RESOLVED"


class Reservation(StrEnum):
    HELD = "HELD"
    HELD_UNKNOWN = "HELD_UNKNOWN"
    COMMITTED = "COMMITTED"
    RELEASED = "RELEASED"


class RedactMode(StrEnum):
    REFUSE = "REFUSE"
    REDACT = "REDACT"


@dataclass(frozen=True)
class SecretRef:
    # Sample: Make SecretRef("broker-key"). The log stores the name and never the secret value.
    name: str


class Outcome(StrEnum):
    OK = "OK"
    ERROR = "ERROR"


class Decision(StrEnum):
    CHARGED = "CHARGED"
    NOT_CHARGED = "NOT_CHARGED"
    HAPPENED = "HAPPENED"
    NOT_HAPPENED = "NOT_HAPPENED"
    HELD_UNKNOWN = "HELD_UNKNOWN"
    CONTINUE = "CONTINUE"
    STOP = "STOP"


class RecoveryPolicy(StrEnum):
    ON = "ON"
    OFF = "OFF"


@dataclass(frozen=True)
class RunView:
    run_id: str
    tenant: str
    request_key: str
    spec_digest: str
    state: RunState
    generation: int
    owner: str | None
    lease_until: str | None
    resume_count: int
    max_resumes: int
    code_revision: str
    pins: dict[str, str]
    recovery_policy: RecoveryPolicy
    cancel_requested: bool
    last_seq: int
    last_checkpoint_seq: int
    max_micro_usd: int
    reserved_micro_usd: int
    charged_micro_usd: int
    totals_dirty: bool
    end_code: ErrorCode | None
    requester: str
    principal: str
    created_at: str
    wait_code: ErrorCode | None = None


@dataclass(frozen=True)
class Event:
    v: int
    run_id: str
    seq: int
    generation: int
    kind: str
    at: str
    effect_key: str | None
    attempt: int | None
    body: Mapping[str, Any]
    payload_digest: str | None
    prev_digest: str
    digest: str


@dataclass(frozen=True)
class EffectRecord:
    run_id: str
    effect_key: str
    attempt: int
    safety_class: EffectClass
    request_digest: str
    state: EffectState
    reserved_micro_usd: int
    charged_micro_usd: int
    reservation: Reservation
    outcome: Outcome | None = None
    result_digest: str | None = None
    superseded: bool = False
    decision: Decision | None = None


@dataclass(frozen=True)
class CheckpointRecord:
    run_id: str
    seq: int
    state_digest: str
    state_payload_digest: str
    blob_digest: str | None
    workspace_digest: str | None
    pins_digest: str
    segment_root: str
    checkpoint_digest: str


@dataclass(frozen=True)
class Claim:
    run: RunView
    expired: bool
    previous_owner: str | None = None


class ProbeStatus(StrEnum):
    FOUND = "FOUND"
    NOT_FOUND = "NOT_FOUND"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ProbeResult:
    status: ProbeStatus
    result: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CacheEntry:
    # Sample: Read the entry of T-ACME for prompt P-1. Get request bytes, response bytes and source.
    tenant: str
    namespace: str
    key_digest: str
    request_bytes: bytes
    response_bytes: bytes
    source_run_id: str
    source_seq: int
    entry_digest: str
