from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from agencovery.model import AgencoveryError, digest_of, sha256_hex
from agencovery.model.digest import rfc3339
from agencovery.store.memory import MemoryStore
from agencovery.testing.harness import ClaimResult, ContractError

REQUESTER = "U-ANA"
PRINCIPAL = "A-BOOKER"
CAP_MICRO_USD = 100_000
RUN_ID = "R-TRADE-0042"


class TamperMemoryStore(MemoryStore):
    # Sample: Change the body of event 3 of R-TRADE-0042. Verify the chain. Get CHAIN_BROKEN at 3.
    def change_body(self, run_id: str, seq: int, body: dict[str, Any]) -> None:
        with self._lock:
            events = self._runs[run_id].events
            events[seq - 1] = replace(events[seq - 1], body=body)

    def change_version(self, run_id: str, seq: int, version: int) -> None:
        # Sample: Set v of event 3 of R-TRADE-0042 to 2. Verify the chain. Get CHAIN_BROKEN at 3.
        with self._lock:
            events = self._runs[run_id].events
            events[seq - 1] = replace(events[seq - 1], v=version)

    def remove_last_event(self, run_id: str) -> None:
        # Sample: Remove event 6 of R-TRADE-0042. Verify the chain. Get CHAIN_BROKEN.
        with self._lock:
            self._runs[run_id].events.pop()

    def purge_audit_rows(self) -> list[dict[str, Any]]:
        # Sample: Purge 1 payload. Read the audit rows. Get 1 row.
        with self._lock:
            return list(self._purge_audit)


def event_dict(event: Any) -> dict[str, Any]:
    # Sample: Read event 7 of R-TRADE-0042. Get seq 7, kind EFFECT_RECEIPT and a copy of the body.
    return {
        "seq": event.seq,
        "kind": event.kind,
        "generation": event.generation,
        "attempt": event.attempt,
        "effect_key": event.effect_key,
        "body": dict(event.body),
        "digest": event.digest,
    }


class MemoryHarness:
    # Sample: Wrap MemoryStore with a fake clock. Map each AgencoveryError to a ContractError.
    def __init__(self) -> None:
        self._now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
        self._store = TamperMemoryStore(clock=lambda: self._now)
        self._ids: dict[str, str] = {}
        self._tenants: dict[str, str] = {}

    def reset(self) -> None:
        # Sample: Drop R-TRADE-0042 and its events. Start empty with the clock at 10:00:00.
        self.__init__()  # type: ignore[misc]

    def _sid(self, run_id: str) -> str:
        # Sample: Map the contract ID R-TRADE-0042 to the store ID made at create time.
        return self._ids.get(run_id, run_id)

    def _cid(self, store_run_id: str) -> str:
        for contract_id, store_id in self._ids.items():
            if store_id == store_run_id:
                return contract_id
        return store_run_id

    def _tenant_of(self, run_id: str, tenant: str | None) -> str:
        # Sample: Call get_run for R-TRADE-0042. Pass tenant T-ACME unless a test names another.
        return tenant or self._tenants.get(run_id, "T-ACME")

    def _raw(self, name: str, run_id: str, *args: Any, tenant: str | None = None, **kw: Any) -> Any:
        kw["tenant"] = self._tenant_of(run_id, tenant)
        return getattr(self._store, name)(self._sid(run_id), *args, **kw)

    def _call(
        self, name: str, run_id: str, *args: Any, tenant: str | None = None, **kw: Any
    ) -> Any:
        # Sample: Call append_note for R-TRADE-0042. Map STALE_GENERATION to ContractError.
        try:
            return self._raw(name, run_id, *args, tenant=tenant, **kw)
        except AgencoveryError as error:
            detail = error.detail.replace(self._sid(run_id), run_id)
            raise ContractError(error.code.value, detail) from error

    def _key(self, run_id: str, effect_key: str, raw_key: bool = False) -> str:
        # Sample: Map the key lot-1 of run R1 to digest_of(["R1", 0, "lot-1"]).
        if raw_key:
            return effect_key
        return digest_of([self._sid(run_id), 0, effect_key])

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
    ) -> None:
        # Sample: Create R-TRADE-0042 for T-ACME with rev-a1, cap 100000. Read it back as PENDING.
        self._tenants[run_id] = tenant
        try:
            self._ids[run_id] = self._store.create_run(
                tenant=tenant,
                request_key=run_id,
                spec_digest=spec_digest or digest_of({"spec": run_id}),
                pins=pins or {"model": "scripted-1"},
                code_revision=code_revision,
                max_micro_usd=CAP_MICRO_USD if max_micro_usd is None else max_micro_usd,
                requester=requester or REQUESTER,
                principal=principal or PRINCIPAL,
                recovery_policy="ON" if recovery else "OFF",
                max_resumes=max_resumes,
            )
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def claim(
        self,
        worker: str,
        revisions: list[str],
        worker_clock_offset_s: int = 0,
        lease_seconds: int | None = None,
        tenant: str | None = None,
    ) -> ClaimResult | None:
        # Sample: Claim as W2 with a clock 300 s fast. The store ignores the offset.
        extra = {} if lease_seconds is None else {"lease_seconds": lease_seconds}
        candidates = (
            [tenant]
            if tenant is not None
            else (list(dict.fromkeys(self._tenants.values())) or ["T-ACME"])
        )
        got = None
        try:
            for scoped in candidates:
                got = self._store.claim(
                    tenant=scoped, worker=worker, code_revisions=revisions, **extra
                )
                if got is not None:
                    break
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error
        if got is None:
            return None
        return ClaimResult(self._cid(got.run.run_id), got.run.generation, got.run.state.value)

    def advance_clock(self, seconds: int) -> None:
        # Sample: Advance the clock 31 s. The lease of 30 s ends.
        self._now = self._now + timedelta(seconds=seconds)

    def run_state(self, run_id: str) -> str:
        return self.run_info(run_id)["state"]

    def run_info(self, run_id: str) -> dict[str, Any]:
        # Sample: Read a FAILED run. Get state FAILED, end_code RESUME_LIMIT, resume_count 3.
        view = self._call("get_run", run_id)
        return {
            "state": view.state.value,
            "generation": view.generation,
            "end_code": view.end_code,
            "resume_count": view.resume_count,
            "wait_code": getattr(view, "wait_code", None),
            "cancel_requested": view.cancel_requested,
            "reserved_micro_usd": view.reserved_micro_usd,
            "charged_micro_usd": view.charged_micro_usd,
        }

    def append_note(self, run_id: str, generation: int, body: dict[str, Any]) -> None:
        self._call("append_note", run_id, generation, app_kind="stage", body=body)

    def append_engine_event(
        self, run_id: str, generation: int, kind: str, body: dict[str, Any]
    ) -> None:
        # Sample: Append the engine event BOGUS to R-TRADE-0042. Get BAD_ARGUMENT.
        self._call("append_engine_event", run_id, generation, kind=kind, body=body)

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
    ) -> dict[str, Any]:
        # Sample: Write intent lot-1, EXTERNAL_IDEMPOTENT, reserve 0, attempt 1.
        key = self._key(run_id, effect_key, raw_key)
        return event_dict(
            self._call(
                "write_intent",
                run_id,
                generation,
                effect_key=key,
                attempt=attempt,
                safety_class=kind,
                request_digest=digest_of({"effect_key": effect_key}),
                request_payload_digest=payload_digest,
                reserve_micro_usd=reserve_micro_usd,
            )
        )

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
    ) -> dict[str, Any]:
        # Sample: Write receipt lot-1 with 100 shares, outcome OK, charge 0, attempt 1.
        extra = {} if usage is None else {"usage": usage}
        return event_dict(
            self._call(
                "write_receipt",
                run_id,
                generation,
                effect_key=self._key(run_id, effect_key),
                attempt=attempt,
                outcome=outcome,
                error_class="TIMEOUT" if outcome == "ERROR" else None,
                result_digest=result_digest or digest_of(result),
                result_payload_digest=result_payload_digest,
                charge_micro_usd=charge_micro_usd,
                **extra,
            )
        )

    def write_resolved(
        self,
        run_id: str,
        generation: int,
        effect_key: str,
        decision: str,
        actor: str,
        attempt: int = 1,
        result_payload_digest: str | None = None,
    ) -> dict[str, Any]:
        # Sample: Resolve model call turn-2 as HELD_UNKNOWN by U-OPS. The reserve stays held.
        return event_dict(
            self._call(
                "write_resolved",
                run_id,
                generation,
                effect_key=self._key(run_id, effect_key),
                attempt=attempt,
                decision=decision,
                actor=actor,
                evidence_digest=None,
                result_payload_digest=result_payload_digest,
            )
        )

    def mark_review(self, run_id: str, generation: int, effect_key: str, code: str) -> None:
        # Sample: Mark review for lot-1 with EFFECT_OUTCOME_UNKNOWN. The state is NEEDS_REVIEW.
        self._call(
            "mark_review", run_id, generation, effect_key=self._key(run_id, effect_key), code=code
        )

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
    ) -> dict[str, Any]:
        # Sample: U-OPS resolves lot-1 as HAPPENED with the digest of booking B-77.
        extra = {} if review_seq is None else {"review_seq": review_seq}
        return event_dict(
            self._call(
                "resolve_review",
                run_id,
                effect_key=self._key(run_id, effect_key),
                decision=decision,
                actor=actor,
                evidence_digest=None,
                result_digest=None if result is None else digest_of(result),
                result_payload_digest=result_payload_digest,
                stop_state=stop_state,
                **extra,
            )
        )

    def checkpoint(
        self, run_id: str, generation: int, state_bytes: bytes | None = None, put: bool = True
    ) -> None:
        # Sample: Checkpoint after the receipt of lot-1. Get a CHECKPOINT event.
        raw = state_bytes if state_bytes is not None else f"{run_id}:{generation}".encode()
        state = sha256_hex(raw)
        stored = state
        if put:
            stored = self.put_payload(self._tenant_of(run_id, None), raw)
        self._call(
            "checkpoint",
            run_id,
            generation,
            state_digest=state,
            state_payload_digest=stored,
            blob_digest=None,
            workspace_digest=None,
            pins_digest=digest_of({"model": "scripted-1"}),
        )

    def end(
        self, run_id: str, generation: int | None, state: str, code: str | None
    ) -> dict[str, Any]:
        # Sample: End R-TRADE-0042 as SUCCEEDED in generation 1.
        gen = 0 if generation is None else generation
        return event_dict(self._call("end", run_id, gen, state=state, code=code))

    def request_cancel(self, run_id: str, actor: str, tenant: str | None = None) -> dict[str, Any]:
        # Sample: U-ANA cancels a PENDING run. The state becomes CANCELLED.
        return event_dict(self._call("request_cancel", run_id, actor=actor, tenant=tenant))

    def heartbeat(self, run_id: str, generation: int, lease_seconds: int = 30) -> str:
        # Sample: W1 sends a heartbeat for 30 s. Get the new lease end.
        return str(self._call("heartbeat", run_id, generation, lease_seconds=lease_seconds))

    def sweep(self) -> list[str]:
        # Sample: Expire the lease of a run with recovery off. Sweep. Get its contract ID.
        return [self._cid(item) for item in self._store.sweep(global_maintenance=True)]

    def configure_payloads(
        self, tenant_keys: dict[str, bytes] | None, retention_seconds: int | None
    ) -> None:
        # Sample: Key T-ACME with a key. Keep payloads for 86400 s. Later puts follow both rules.
        self._store._payload_keys = dict(tenant_keys or {})
        self._store._payload_retention = retention_seconds

    def put_payload(self, tenant: str, data: bytes) -> str:
        return str(self._store.put_payload(tenant=tenant, data=data))

    def get_payload(self, tenant: str, digest: str) -> bytes:
        # Sample: Read a digest of T-ACME as T-OTHER. Get the store code.
        try:
            return bytes(self._store.get_payload(digest, tenant=tenant))
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def purge_payloads(self, run_id: str, actor: str, reason: str = "retention") -> int:
        # Sample: U-OPS purges ended run R-TRADE-0042. Get the count of removed payloads.
        return int(self._call("purge_payloads", run_id, actor=actor, reason=reason))

    def purge_audit_count(self) -> int:
        # Sample: Purge 1 payload. Read the audit rows of the store. Get 1.
        return len(self._store.purge_audit_rows())

    def event_kinds(self, run_id: str) -> list[str]:
        return [e["kind"] for e in self.events(run_id)]

    def events(self, run_id: str) -> list[dict[str, Any]]:
        # Sample: Read the events of R-TRADE-0042. Get seq 1 RUN_CREATED first.
        return [event_dict(e) for e in self._call("read_events", run_id)]

    def read_effects(self, run_id: str) -> list[dict[str, Any]]:
        # Sample: Read the effects of R-TRADE-0042. Get lot-1 attempt 1 as RECEIPTED.
        return [
            {
                "effect_key": e.effect_key,
                "attempt": e.attempt,
                "state": e.state.value,
                "reservation": e.reservation.value,
                "reserved_micro_usd": e.reserved_micro_usd,
                "charged_micro_usd": e.charged_micro_usd,
            }
            for e in self._call("read_effects", run_id)
        ]

    def raw_call(self, name: str, args: dict[str, Any]) -> tuple[str, str]:
        # Sample: Call heartbeat for R-TRADE-0042 with lease_seconds 1.5. Get a code, no raw error.
        kw = dict(args)
        pos: list[Any] = []
        for key in ("run_id", "generation", "digest"):
            if key in kw:
                value = kw.pop(key)
                pos.append(
                    self._sid(value) if key == "run_id" and isinstance(value, str) else value
                )
        if kw.get("effect_key") in ("lot-1", "turn-2"):
            kw["effect_key"] = self._key(RUN_ID, kw["effect_key"])
        try:
            getattr(self._store, name)(*pos, **kw)
        except AgencoveryError as error:
            return error.code.value, error.detail
        except Exception as error:
            return "RAW:" + type(error).__name__, str(error)
        return "OK", ""

    def mutate_returned(self, run_id: str, source: str) -> None:
        # Sample: Read events of R-TRADE-0042. Add a key to its body. The log stays equal.
        if source == "read_events":
            event = self._raw("read_events", run_id)[0]
        else:
            event = self._raw("request_cancel", run_id, actor="U-ANA")
        try:
            event.body["tampered"] = True
        except TypeError:
            return

    def _store_time(self, seconds: int) -> str:
        # Sample: Store clock 10:00:00. Add 60 s. Get "2026-12-04T10:01:00.000000Z".
        return rfc3339(self._now + timedelta(seconds=seconds))

    def cache_put(
        self,
        tenant: str,
        namespace: str,
        request_bytes: bytes,
        response_bytes: bytes,
        run_id: str,
        source_seq: int,
    ) -> str:
        # Sample: Put P-1 and A-1 of T-ACME in "replay" from R-TRADE-0042 seq 7. Get the key digest.
        try:
            return str(
                self._store.cache_put(
                    tenant=tenant,
                    namespace=namespace,
                    request_bytes=request_bytes,
                    response_bytes=response_bytes,
                    source_run_id=self._sid(run_id),
                    source_seq=source_seq,
                )
            )
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def cache_get(self, tenant: str, namespace: str, key_digest: str) -> dict[str, Any] | None:
        # Sample: Get P-1 of T-ACME. Get a dict with both byte strings. Get a revoked P-1. Get none.
        try:
            entry = self._store.cache_get(tenant=tenant, namespace=namespace, key_digest=key_digest)
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error
        return None if entry is None else asdict(entry)

    def cache_revoke(
        self, tenant: str, namespace: str, key_digest: str, actor: str, reason: str
    ) -> bool:
        # Sample: U-OPS revokes P-1 for "bad answer". Get true. Revoke again. Get false.
        try:
            return bool(
                self._store.cache_revoke(
                    tenant=tenant,
                    namespace=namespace,
                    key_digest=key_digest,
                    actor=actor,
                    reason=reason,
                )
            )
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def open_gate(
        self,
        run_id: str,
        generation: int,
        gate_id: str,
        proposal_digest: str,
        expires_in_s: int | None = None,
    ) -> dict[str, Any]:
        # Sample: Open G-1 for digest D1 with expiry in 3600 s. The state becomes WAITING.
        expires = None if expires_in_s is None else self._store_time(expires_in_s)
        return event_dict(
            self._call(
                "open_gate",
                run_id,
                generation,
                gate_id=gate_id,
                proposal_digest=proposal_digest,
                expires_at=expires,
            )
        )

    def decide_gate(
        self,
        run_id: str,
        gate_id: str,
        proposal_digest: str,
        decision: str,
        actor: str,
        tenant: str | None = None,
    ) -> dict[str, Any]:
        # Sample: U-OPS sends APPROVE for G-1 with digest D1. The state becomes PENDING.
        return event_dict(
            self._call(
                "decide_gate",
                run_id,
                tenant=tenant,
                gate_id=gate_id,
                proposal_digest=proposal_digest,
                decision=decision,
                actor=actor,
            )
        )

    def set_timer(
        self, run_id: str, generation: int, timer_id: str, fire_in_s: int
    ) -> dict[str, Any]:
        # Sample: Set T-1 to fire in 60 s. The state becomes WAITING.
        return event_dict(
            self._call(
                "set_timer",
                run_id,
                generation,
                timer_id=timer_id,
                fire_at=self._store_time(fire_in_s),
            )
        )

    def fire_due_timers(self) -> list[tuple[str, str]]:
        # Sample: Fire the due timers. Get (R-TRADE-0042, T-1).
        try:
            return [(self._cid(r), t) for r, t in self._store.fire_due_timers()]
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def expire_due_gates(self) -> list[tuple[str, str]]:
        # Sample: Expire the due gates. Get (R-TRADE-0042, G-1).
        try:
            return [(self._cid(r), g) for r, g in self._store.expire_due_gates()]
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def fork_run(
        self,
        parent_id: str,
        checkpoint_seq: int,
        fork_id: str,
        pins: dict[str, str] | None = None,
        max_micro_usd: int | None = None,
        tenant: str | None = None,
    ) -> None:
        # Sample: Fork R-TRADE-0042 at checkpoint 3 as R-TRADE-0042-F1. Read it back as PENDING.
        who = self._tenant_of(parent_id, tenant)
        self._tenants.setdefault(fork_id, who)
        try:
            self._ids[fork_id] = self._store.fork_run(
                self._sid(parent_id),
                tenant=who,
                checkpoint_seq=checkpoint_seq,
                request_key=fork_id,
                pin_overrides=pins,
                max_micro_usd=CAP_MICRO_USD if max_micro_usd is None else max_micro_usd,
                requester=REQUESTER,
                principal=PRINCIPAL,
            )
        except AgencoveryError as error:
            raise ContractError(error.code.value) from error

    def checkpoint_info(self, run_id: str) -> dict[str, Any] | None:
        # Sample: Read the latest checkpoint of R-TRADE-0042. Get seq 3 and its state digest.
        found = self._call("latest_checkpoint", run_id)
        if found is None:
            return None
        return {
            "seq": found.seq,
            "state_digest": found.state_digest,
            "state_payload_digest": found.state_payload_digest,
            "workspace_digest": found.workspace_digest,
            "blob_digest": found.blob_digest,
        }

    def run_pins(self, run_id: str) -> dict[str, str]:
        # Sample: Read the pins of a fork with model scripted-2. Get {"model": "scripted-2"}.
        return dict(self._call("get_run", run_id).pins)

    def store_run_id(self, run_id: str) -> str:
        # Sample: Map the contract ID R-TRADE-0042 to the store ID. Get "R-" and 16 hex digits.
        return self._sid(run_id)

    def effect_reservation(self, run_id: str, effect_key: str, attempt: int = 1) -> str:
        # Sample: Read the reservation of turn-2 attempt 1 after FAILED. Get HELD_UNKNOWN.
        key = self._key(run_id, effect_key)
        for record in self._call("read_effects", run_id):
            if (record.effect_key, record.attempt) == (key, attempt):
                return str(record.reservation.value)
        raise ContractError("NOT_FOUND")

    def verify_chain(self, run_id: str) -> int | None:
        # Sample: Verify a run with event 3 changed. Get the number 3.
        try:
            self._raw("verify_chain", run_id)
        except AgencoveryError as error:
            if error.code.value != "CHAIN_BROKEN":
                raise ContractError(error.code.value) from error
            return int(error.detail.split()[-1])
        return None

    def tamper_event(self, run_id: str, seq: int) -> None:
        # Sample: Change the body of event 3 with the test subclass.
        self._store.change_body(self._sid(run_id), seq, {"tampered": True})

    def tamper_version(self, run_id: str, seq: int) -> None:
        # Sample: Set v of event 3 to 2 with the test subclass.
        self._store.change_version(self._sid(run_id), seq, 2)

    def drop_last_event(self, run_id: str) -> None:
        # Sample: Remove event 6 with the test subclass.
        self._store.remove_last_event(self._sid(run_id))

    def call_as_tenant(self, tenant: str, name: str, run_id: str) -> None:
        # Sample: Call get_run for R-TRADE-0042 as T-OTHER. Get RUN_NOT_FOUND when the store checks.
        d = digest_of({"probe": name})
        fenced: dict[str, dict[str, Any]] = {
            "heartbeat": {},
            "append_note": {"app_kind": "stage", "body": {"stage": "BUILD"}},
            "append_engine_event": {"kind": "RESUMED", "body": {}},
            "write_intent": {
                "effect_key": d,
                "attempt": 1,
                "safety_class": "EXTERNAL_IDEMPOTENT",
                "request_digest": d,
                "request_payload_digest": None,
                "reserve_micro_usd": 0,
            },
            "write_receipt": {
                "effect_key": d,
                "attempt": 1,
                "outcome": "OK",
                "error_class": None,
                "result_digest": d,
                "result_payload_digest": None,
                "charge_micro_usd": 0,
            },
            "write_resolved": {
                "effect_key": d,
                "attempt": 1,
                "decision": "NOT_HAPPENED",
                "actor": "U-OPS",
                "evidence_digest": None,
            },
            "checkpoint": {
                "state_digest": d,
                "state_payload_digest": d,
                "blob_digest": None,
                "workspace_digest": None,
                "pins_digest": d,
            },
            "end": {"state": "SUCCEEDED", "code": None},
            "mark_review": {"effect_key": d, "code": "EFFECT_OUTCOME_UNKNOWN"},
        }
        plain: dict[str, dict[str, Any]] = {
            "request_cancel": {"actor": "U-ANA"},
            "resolve_review": {
                "effect_key": d,
                "decision": "CONTINUE",
                "actor": "U-OPS",
                "evidence_digest": None,
            },
            "purge_payloads": {"actor": "U-OPS", "reason": "retention"},
        }
        if name in fenced:
            self._call(name, run_id, 1, tenant=tenant, **fenced[name])
        else:
            self._call(name, run_id, tenant=tenant, **plain.get(name, {}))
