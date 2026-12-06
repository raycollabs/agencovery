from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ContractError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ClaimResult:
    run_id: str
    generation: int
    state: str


class StoreHarness(Protocol):
    def create_run(
        self,
        run_id: str,
        tenant: str,
        code_revision: str,
        max_resumes: int = 3,
        recovery: bool = True,
        spec_digest: str | None = None,
        max_micro_usd: int | None = None,
        pins: dict[str, str] | None = None,
        requester: str | None = None,
        principal: str | None = None,
    ) -> None: ...

    def claim(
        self,
        worker: str,
        revisions: list[str],
        worker_clock_offset_s: int = 0,
        lease_seconds: int | None = None,
    ) -> ClaimResult | None: ...

    def reset(self) -> None: ...

    def advance_clock(self, seconds: int) -> None: ...

    def run_state(self, run_id: str) -> str: ...

    def run_info(self, run_id: str) -> dict[str, Any]: ...

    def append_note(self, run_id: str, generation: int, body: dict[str, Any]) -> None: ...

    def append_engine_event(
        self, run_id: str, generation: int, kind: str, body: dict[str, Any]
    ) -> None: ...

    def write_intent(
        self,
        run_id: str,
        generation: int,
        effect_key: str,
        kind: str,
        reserve_micro_usd: int,
        attempt: int = 1,
        payload_digest: str | None = None,
        raw_key: bool = False,
    ) -> dict[str, Any]: ...

    def write_receipt(
        self,
        run_id: str,
        generation: int,
        effect_key: str,
        result: dict[str, Any],
        attempt: int = 1,
        outcome: str = "OK",
        charge_micro_usd: int = 0,
        result_digest: str | None = None,
        usage: dict[str, int] | None = None,
        result_payload_digest: str | None = None,
    ) -> dict[str, Any]: ...

    def write_resolved(
        self,
        run_id: str,
        generation: int,
        effect_key: str,
        decision: str,
        actor: str,
        attempt: int = 1,
        result_payload_digest: str | None = None,
    ) -> dict[str, Any]: ...

    def mark_review(self, run_id: str, generation: int, effect_key: str, code: str) -> None: ...

    def resolve_review(
        self,
        run_id: str,
        effect_key: str,
        decision: str,
        actor: str,
        result: dict[str, Any] | None = None,
        stop_state: str = "FAILED",
        result_payload_digest: str | None = None,
        review_seq: int | None = None,
    ) -> dict[str, Any]: ...

    def checkpoint(
        self, run_id: str, generation: int, state_bytes: bytes | None = None, put: bool = True
    ) -> None: ...

    def end(
        self, run_id: str, generation: int | None, state: str, code: str | None
    ) -> dict[str, Any]: ...

    def request_cancel(
        self, run_id: str, actor: str, tenant: str | None = None
    ) -> dict[str, Any]: ...

    def heartbeat(self, run_id: str, generation: int, lease_seconds: int = 30) -> str: ...

    def read_effects(self, run_id: str) -> list[dict[str, Any]]: ...

    def raw_call(self, name: str, args: dict[str, Any]) -> tuple[str, str]: ...

    def mutate_returned(self, run_id: str, source: str) -> None: ...

    def sweep(self) -> list[str]: ...

    def put_payload(self, tenant: str, data: bytes) -> str: ...

    def get_payload(self, tenant: str, digest: str) -> bytes: ...

    def purge_payloads(self, run_id: str, actor: str, reason: str = "retention") -> int: ...

    def purge_audit_count(self) -> int: ...

    def event_kinds(self, run_id: str) -> list[str]: ...

    def events(self, run_id: str) -> list[dict[str, Any]]: ...

    def effect_reservation(self, run_id: str, effect_key: str, attempt: int = 1) -> str: ...

    def verify_chain(self, run_id: str) -> int | None: ...

    def tamper_event(self, run_id: str, seq: int) -> None: ...

    def tamper_version(self, run_id: str, seq: int) -> None: ...

    def drop_last_event(self, run_id: str) -> None: ...

    def call_as_tenant(self, tenant: str, name: str, run_id: str) -> None: ...
