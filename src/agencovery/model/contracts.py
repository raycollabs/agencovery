from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from agencovery.model.digest import require_digest
from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.model.types import Reservation

CONTRACT_SCHEMA_VERSION = "1.0"


class RecoveryOutcome(StrEnum):
    PENDING = "PENDING"
    IN_FLIGHT = "IN_FLIGHT"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    LOST_OWNERSHIP = "LOST_OWNERSHIP"


class AnchorStatus(StrEnum):
    ANCHORED = "ANCHORED"
    ANCHOR_MISSING = "ANCHOR_MISSING"
    ANCHOR_MISMATCH = "ANCHOR_MISMATCH"
    ANCHOR_ROLLBACK = "ANCHOR_ROLLBACK"
    ANCHOR_STALE = "ANCHOR_STALE"
    ANCHOR_UNVERIFIED = "ANCHOR_UNVERIFIED"


def require_tenant(tenant: str | None) -> str:
    # Sample: Pass "" or None. Raise TENANT_SCOPE_REQUIRED. Pass "T-ACME". Return "T-ACME".
    if not isinstance(tenant, str) or not tenant.strip():
        raise AgencoveryError(ErrorCode.TENANT_SCOPE_REQUIRED, "tenant scope must be non-empty")
    return tenant.strip()


@dataclass(frozen=True)
class ClaimScope:
    # Sample: Build ClaimScope.single("T-ACME"). Rejects empty or blank scopes. Never means all
    # tenants.
    tenants: frozenset[str]
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.tenants:
            raise AgencoveryError(
                ErrorCode.TENANT_SCOPE_REQUIRED, "claim scope requires at least one tenant"
            )
        normalized = frozenset(require_tenant(t) for t in self.tenants)
        object.__setattr__(self, "tenants", normalized)

    @classmethod
    def single(cls, tenant: str) -> "ClaimScope":
        return cls(tenants=frozenset({require_tenant(tenant)}))

    @classmethod
    def of(cls, tenants: Iterable[str]) -> "ClaimScope":
        return cls(tenants=frozenset(require_tenant(t) for t in tenants))

    def allows(self, tenant: str) -> bool:
        return tenant in self.tenants

    def check_returned(self, tenant: str) -> None:
        if not self.allows(tenant):
            raise AgencoveryError(
                ErrorCode.TENANT_MISMATCH,
                f"returned tenant {tenant!r} is outside claim scope",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "tenants": sorted(self.tenants),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ClaimScope":
        ver = data.get("schemaVersion")
        if ver != CONTRACT_SCHEMA_VERSION:
            raise AgencoveryError(ErrorCode.SCHEMA_VERSION_UNKNOWN, str(ver))
        raw = data.get("tenants")
        if not isinstance(raw, list) or not all(isinstance(t, str) for t in raw):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "tenants")
        return cls(tenants=frozenset(raw), schema_version=ver)


@dataclass(frozen=True)
class SafePayload:
    # Sample: Holds minimized display/replay fields separately from business identity_digest.
    identity_digest: str
    display_digest: str
    redacted_body: Mapping[str, Any]
    replay_fields: Mapping[str, Any] = field(default_factory=dict)
    redacted_paths: tuple[str, ...] = ()
    secret_refs: tuple[str, ...] = ()
    unsafe_reason: str | None = None
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        require_digest(self.identity_digest)
        require_digest(self.display_digest)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "identityDigest": self.identity_digest,
            "displayDigest": self.display_digest,
            "redactedBody": dict(self.redacted_body),
            "replayFields": dict(self.replay_fields),
            "redactedPaths": list(self.redacted_paths),
            "secretRefs": list(self.secret_refs),
            "unsafeReason": self.unsafe_reason,
        }


@dataclass(frozen=True)
class DispatchContext:
    # Sample: Binds stable operation_id and provider_idempotency_key across worker/generation
    # changes.
    tenant: str
    run_id: str
    operation_id: str
    effect_key: str
    provider_idempotency_key: str
    resource: str
    operation: str
    input_identity_digest: str
    generation: int
    attempt: int
    lease_expires_at: str | None = None
    deadline_monotonic: float | None = None
    fencing_supported: bool = False
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        require_tenant(self.tenant)
        if not self.operation_id or not self.provider_idempotency_key:
            raise AgencoveryError(
                ErrorCode.BAD_ARGUMENT, "operation_id and provider_idempotency_key are required"
            )
        require_digest(self.input_identity_digest)
        if self.generation < 0 or self.attempt < 1:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "generation/attempt out of range")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "tenant": self.tenant,
            "runId": self.run_id,
            "operationId": self.operation_id,
            "effectKey": self.effect_key,
            "providerIdempotencyKey": self.provider_idempotency_key,
            "resource": self.resource,
            "operation": self.operation,
            "inputIdentityDigest": self.input_identity_digest,
            "generation": self.generation,
            "attempt": self.attempt,
            "leaseExpiresAt": self.lease_expires_at,
            "fencingSupported": self.fencing_supported,
        }


@dataclass(frozen=True)
class RecoveryAssessment:
    # Sample: Read projection consumed by Tunrai M8 and Agencution. Omits raw requests, secrets and
    # traces.
    tenant_ref: str
    run_id: str
    generation: int
    evidence_revision: int
    outcome: RecoveryOutcome
    reason_code: str
    safe_next_actions: tuple[str, ...]
    operation_id: str | None = None
    effect_key: str | None = None
    attempt: int | None = None
    reservation_state: Reservation | None = None
    receipt_ref: str | None = None
    next_check_at: str | None = None
    team_ref: str | None = None
    session_ref: str | None = None
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        require_tenant(self.tenant_ref)
        if not self.run_id or not self.reason_code:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "run_id and reason_code are required")
        if self.generation < 0 or self.evidence_revision < 0:
            raise AgencoveryError(
                ErrorCode.BAD_ARGUMENT, "generation and evidence_revision must be non-negative"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "tenantRef": self.tenant_ref,
            "runId": self.run_id,
            "operationId": self.operation_id,
            "effectKey": self.effect_key,
            "attempt": self.attempt,
            "generation": self.generation,
            "evidenceRevision": self.evidence_revision,
            "outcome": self.outcome.value,
            "reasonCode": self.reason_code,
            "safeNextActions": list(self.safe_next_actions),
            "reservationState": self.reservation_state.value if self.reservation_state else None,
            "receiptRef": self.receipt_ref,
            "nextCheckAt": self.next_check_at,
            "teamRef": self.team_ref,
            "sessionRef": self.session_ref,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RecoveryAssessment":
        ver = data.get("schemaVersion")
        if ver != CONTRACT_SCHEMA_VERSION:
            raise AgencoveryError(ErrorCode.SCHEMA_VERSION_UNKNOWN, str(ver))
        for forbidden in ("rawRequest", "credentials", "apiKey", "stackTrace", "traceback"):
            if forbidden in data:
                raise AgencoveryError(ErrorCode.UNSAFE_PAYLOAD, f"forbidden field {forbidden}")
        actions = data.get("safeNextActions")
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "safeNextActions")
        res_raw = data.get("reservationState")
        res = Reservation(res_raw) if isinstance(res_raw, str) else None
        return cls(
            schema_version=ver,
            tenant_ref=str(data["tenantRef"]),
            run_id=str(data["runId"]),
            operation_id=data.get("operationId"),
            effect_key=data.get("effectKey"),
            attempt=data.get("attempt"),
            generation=int(data["generation"]),
            evidence_revision=int(data["evidenceRevision"]),
            outcome=RecoveryOutcome(str(data["outcome"])),
            reason_code=str(data["reasonCode"]),
            safe_next_actions=tuple(actions),
            reservation_state=res,
            receipt_ref=data.get("receiptRef"),
            next_check_at=data.get("nextCheckAt"),
            team_ref=data.get("teamRef"),
            session_ref=data.get("sessionRef"),
        )


@dataclass(frozen=True)
class AnchorReceipt:
    tenant_ref: str
    run_id: str
    seq: int
    chain_digest: str
    digest_format: str
    checkpoint_at: str
    prev_receipt_id: str | None
    receipt_id: str
    signer_id: str
    key_version: str
    signature: str
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        require_tenant(self.tenant_ref)
        require_digest(self.chain_digest)
        if self.seq < 0:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "seq must be non-negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "tenantRef": self.tenant_ref,
            "runId": self.run_id,
            "seq": self.seq,
            "chainDigest": self.chain_digest,
            "digestFormat": self.digest_format,
            "checkpointAt": self.checkpoint_at,
            "prevReceiptId": self.prev_receipt_id,
            "receiptId": self.receipt_id,
            "signerId": self.signer_id,
            "keyVersion": self.key_version,
            "signature": self.signature,
        }
