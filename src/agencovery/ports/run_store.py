from datetime import datetime
from typing import Any, Protocol

from agencovery.model import (
    CacheEntry,
    CheckpointRecord,
    Claim,
    Decision,
    EffectClass,
    EffectRecord,
    ErrorCode,
    Event,
    Outcome,
    RecoveryPolicy,
    RunState,
    RunView,
)


class RunStore(Protocol):
    def health(self) -> None: ...

    def create_run(
        self,
        *,
        tenant: str,
        request_key: str,
        spec_digest: str,
        pins: dict[str, str],
        code_revision: str,
        max_micro_usd: int,
        requester: str,
        principal: str,
        recovery_policy: RecoveryPolicy = RecoveryPolicy.ON,
        max_resumes: int = 3,
    ) -> str: ...

    def get_run(self, run_id: str, *, tenant: str) -> RunView: ...

    def claim(
        self, *, tenant: str, worker: str, code_revisions: list[str], lease_seconds: int = 30
    ) -> Claim | None: ...

    def heartbeat(
        self, run_id: str, generation: int, *, tenant: str, lease_seconds: int = 30
    ) -> str: ...

    def write_intent(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        effect_key: str,
        attempt: int,
        safety_class: EffectClass,
        request_digest: str,
        request_payload_digest: str | None,
        reserve_micro_usd: int,
    ) -> Event: ...

    def write_receipt(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        effect_key: str,
        attempt: int,
        outcome: Outcome,
        error_class: str | None,
        result_digest: str | None,
        result_payload_digest: str | None,
        charge_micro_usd: int,
        usage: dict[str, int] | None = None,
    ) -> Event: ...

    def write_resolved(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        effect_key: str,
        attempt: int,
        decision: Decision,
        actor: str,
        evidence_digest: str | None,
        result_digest: str | None = None,
        result_payload_digest: str | None = None,
    ) -> Event: ...

    def append_note(
        self, run_id: str, generation: int, *, tenant: str, app_kind: str, body: dict[str, Any]
    ) -> Event: ...

    def append_engine_event(
        self, run_id: str, generation: int, *, tenant: str, kind: str, body: dict[str, Any]
    ) -> Event: ...

    def checkpoint(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        state_digest: str,
        state_payload_digest: str,
        blob_digest: str | None,
        workspace_digest: str | None,
        pins_digest: str,
    ) -> CheckpointRecord: ...

    def end(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        state: RunState,
        code: ErrorCode | None,
    ) -> Event: ...

    def read_events(self, run_id: str, *, tenant: str, after_seq: int = 0) -> list[Event]: ...

    def latest_checkpoint(self, run_id: str, *, tenant: str) -> CheckpointRecord | None: ...

    def read_effects(self, run_id: str, *, tenant: str) -> list[EffectRecord]: ...

    def verify_chain(self, run_id: str, *, tenant: str) -> None: ...

    def request_cancel(self, run_id: str, *, tenant: str, actor: str) -> Event: ...

    def mark_review(
        self, run_id: str, generation: int, *, tenant: str, effect_key: str, code: ErrorCode
    ) -> Event: ...

    def resolve_review(
        self,
        run_id: str,
        *,
        tenant: str,
        effect_key: str,
        decision: Decision,
        actor: str,
        evidence_digest: str | None,
        result_digest: str | None = None,
        result_payload_digest: str | None = None,
        stop_state: RunState = RunState.FAILED,
        review_seq: int | None = None,
    ) -> Event: ...

    def put_payload(self, *, tenant: str, data: bytes) -> str: ...

    def get_payload(self, digest: str, *, tenant: str) -> bytes: ...

    def purge_payloads(self, run_id: str, *, tenant: str, actor: str, reason: str) -> int: ...

    def sweep(
        self, *, tenant: str | None = None, global_maintenance: bool = False
    ) -> list[str]: ...

    def open_gate(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        gate_id: str,
        proposal_digest: str,
        expires_at: str | None = None,
    ) -> Event: ...

    def decide_gate(
        self,
        run_id: str,
        *,
        tenant: str,
        gate_id: str,
        proposal_digest: str,
        decision: str,
        actor: str,
    ) -> Event: ...

    def set_timer(
        self, run_id: str, generation: int, *, tenant: str, timer_id: str, fire_at: str
    ) -> Event: ...

    def fire_due_timers(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[tuple[str, str]]: ...

    def expire_due_gates(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[tuple[str, str]]: ...

    def cache_put(
        self,
        *,
        tenant: str,
        namespace: str,
        request_bytes: bytes,
        response_bytes: bytes,
        source_run_id: str,
        source_seq: int,
    ) -> str: ...

    def cache_get(self, *, tenant: str, namespace: str, key_digest: str) -> CacheEntry | None: ...

    def cache_revoke(
        self, *, tenant: str, namespace: str, key_digest: str, actor: str, reason: str
    ) -> bool: ...
    def fork_run(
        self,
        parent_run_id: str,
        *,
        tenant: str,
        checkpoint_seq: int,
        request_key: str,
        pin_overrides: dict[str, str] | None = None,
        max_micro_usd: int,
        requester: str,
        principal: str,
        recovery_policy: RecoveryPolicy = RecoveryPolicy.ON,
        max_resumes: int = 3,
    ) -> str: ...
