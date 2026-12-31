import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from agencovery.engine.admission import AdmissionHook, EffectRequest, admit_effect
from agencovery.engine.dispatch import ControlledDispatcher, ReadOnlyCancelSignal
from agencovery.engine.fold import SUPERSEDED_NOTE, FoldView, MemoEntry, fold
from agencovery.engine.guard import StepGuard
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.model import (
    AgencoveryError,
    Decision,
    DefiniteFailure,
    DispatchContext,
    EffectClass,
    EffectState,
    ErrorCode,
    EventKind,
    Outcome,
    canonical_json,
    digest_of,
    effect_key_for,
)
from agencovery.ports.dispatch import DispatchGateway

NOTE_KEYS_MAX = 40
OPEN_ON_RAISE = frozenset(
    {EffectClass.EXTERNAL_UNSAFE, EffectClass.A2A_CALL, EffectClass.MODEL_CALL}
)


@dataclass(frozen=True)
class EffectResult:
    result: dict[str, Any]
    charge_micro_usd: int = 0
    usage: dict[str, int] | None = None


@dataclass(frozen=True)
class Recorded:
    effect_key: str
    attempt: int
    result: dict[str, Any] | None
    result_digest: str | None
    memo_hit: bool


class EffectRunner:
    def __init__(
        self,
        lease: LeaseKeeper,
        view: FoldView | None = None,
        admission: AdmissionHook | None = None,
        payload_policy: PayloadPolicy | None = None,
    ) -> None:
        # Sample: Make a runner for R-TRADE-0042 with a fold that holds lot 1. Lot 1 is in the memo.
        self.lease = lease
        self.admission = admission
        self.payload_policy = payload_policy or PayloadPolicy()
        self.store = lease.store
        self.view = view or FoldView(lease.run_id)
        self.memo: dict[str, MemoEntry] = dict(self.view.memo)
        self.segment_start = self.view.segment_start_seq
        self.supersede: dict[str, int] = dict(self.view.supersede_generation)
        self._ordinal = 0
        self.guard = StepGuard()

    def start_segment(self, checkpoint_seq: int) -> None:
        # Sample: Checkpoint at seq 12. The next key uses segment 12 and ordinal n:0.
        self.segment_start = checkpoint_seq
        self._ordinal = 0
        self.memo.clear()
        self.supersede.clear()
        self.view = FoldView(self.lease.run_id, segment_start_seq=checkpoint_seq)

    def step_name(self, step: str | None) -> str:
        # Sample: Step "lot-1" stays "lot-1". No step gives "n:0", then "n:1".
        if step is not None:
            return step
        self._ordinal += 1
        return f"n:{self._ordinal - 1}"

    def key_for(self, step: str) -> str:
        # Sample: Step "lot-1" in segment 0 gives one key. Superseded at g2 gives "lot-1~g2".
        key = effect_key_for(self.lease.run_id, self.segment_start, step)
        while key in self.supersede:
            step = f"{step}~g{self.supersede[key]}"
            key = effect_key_for(self.lease.run_id, self.segment_start, step)
        return key

    def headroom(self) -> int:
        # Sample: Cap 100000, held 40000, charged 10000. Get 50000.
        run = self.lease.call(self.store.get_run, self.lease.run_id, tenant=self.lease.tenant)
        return run.max_micro_usd - run.reserved_micro_usd - run.charged_micro_usd

    def _put(self, value: dict[str, Any]) -> str:
        # Sample: Put the lot-1 result of keyed tenant T-ACME. Get the HMAC address of the store.
        data = canonical_json(value)
        return self.lease.call(self.store.put_payload, tenant=self.lease.tenant, data=data)

    def _safe_request(
        self, request: dict[str, Any], safety_class: EffectClass
    ) -> tuple[str, dict[str, Any]]:
        safe = self.payload_policy.minimize_request(request, operation_kind=safety_class.value)
        return safe.identity_digest, dict(safe.redacted_body)

    def _safe_result(self, result: dict[str, Any]) -> dict[str, Any]:
        safe = self.payload_policy.minimize_result(result)
        return dict(safe.redacted_body)

    def _reload_committed_receipt(
        self, key: str, attempt: int, request_digest: str, safety_class: EffectClass
    ) -> Recorded | None:
        self._refresh()
        found = self.memo.get(key)
        if (
            found is not None
            and found.attempt == attempt
            and found.request_digest == request_digest
        ):
            return self._load(found)
        records = [
            r
            for r in self.store.read_effects(self.lease.run_id, tenant=self.lease.tenant)
            if r.effect_key == key and r.attempt == attempt and r.state == EffectState.RECEIPTED
        ]
        if records and records[0].outcome == Outcome.OK:
            rec = records[0]
            if found is not None and found.request_digest == request_digest:
                return self._load(found)
            return Recorded(key, attempt, None, rec.result_digest, True)
        return None

    def _load(self, entry: MemoEntry) -> Recorded:
        result: dict[str, Any] | None = None
        if entry.result_payload_digest is not None:
            data = self.lease.call(
                self.store.get_payload, entry.result_payload_digest, tenant=self.lease.tenant
            )
            result = json.loads(data)
        return Recorded(entry.effect_key, entry.attempt, result, entry.result_digest, True)

    def _refresh(self) -> None:
        events = self.lease.call(
            self.store.read_events,
            self.lease.run_id,
            tenant=self.lease.tenant,
            after_seq=max(self.segment_start - 1, 0),
        )
        base = FoldView(self.lease.run_id, last_seq=max(self.segment_start - 1, 0))
        if events:
            folded = fold(self.lease.run_id, events, base)
            self.memo.update(folded.memo)
            self.supersede.update(folded.supersede_generation)

    def _diverge(self, key: str) -> None:
        # Sample: Lot 1 request differs. Lot 2 booking has a receipt later. Mark SEGMENT_DIVERGED.
        # Sample: Lot 1 request differs. Only reads follow. Note the later keys as superseded.
        lease, view = self.lease, self.view
        if not any(e.key == key for e in view.effects.values()):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, key)
        if view.later_external_write(key) and key not in view.continued:
            lease.call(
                self.store.mark_review,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=key,
                code=ErrorCode.SEGMENT_DIVERGED,
            )
            raise AgencoveryError(ErrorCode.SEGMENT_DIVERGED, key)
        first = min(e.intent_seq for e in view.effects.values() if e.key == key)
        later = sorted({e.key for e in view.effects.values() if e.intent_seq >= first})
        for i in range(0, len(later), NOTE_KEYS_MAX):
            lease.call(
                self.store.append_note,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                app_kind=SUPERSEDED_NOTE,
                body={"keys": later[i : i + NOTE_KEYS_MAX]},
            )
        for name in later:
            self.supersede.setdefault(name, lease.generation)
            self.memo.pop(name, None)

    def run_effect(
        self,
        *,
        step: str | None,
        safety_class: EffectClass,
        request: dict[str, Any],
        call: Callable[[str], EffectResult],
        reserve_micro_usd: int = 0,
    ) -> Recorded:
        # Sample: Book lot 1 of B-77 once. Run the same step again. The second run calls nothing.
        # Sample: Reserve 120000 with a cap of 100000. Raise BUDGET_EXCEEDED. No intent. No call.
        self.lease.check()
        request_digest, stored_request = self._safe_request(request, safety_class)
        name = self.step_name(step)
        # Sample: Pay in two threads with step "pay". One sends. One gets OPERATION_CONFLICT.
        with self.guard.step(f"step:{name}"):
            return self._recorded(
                name, safety_class, stored_request, request_digest, call, reserve_micro_usd
            )

    def _recorded(
        self,
        name: str,
        safety_class: EffectClass,
        stored_request: dict[str, Any],
        request_digest: str,
        call: Callable[[str], EffectResult],
        reserve_micro_usd: int,
    ) -> Recorded:
        key = self.key_for(name)
        entry = self.memo.get(key)
        if entry is not None and entry.request_digest == request_digest:
            if entry.safety_class == EffectClass.LOCAL_WRITE:
                call(key)
            return self._load(entry)
        if entry is not None:
            self._diverge(key)
            key = self.key_for(name)
        return self._live(
            key, safety_class, stored_request, request_digest, call, reserve_micro_usd
        )

    def run_external(
        self,
        *,
        operation_id: str,
        resource: str,
        operation: str,
        request: dict[str, Any],
        gateway: DispatchGateway,
        deadline_monotonic: float | None = None,
    ) -> Recorded:
        # Sample: Reserve R31 in segment 1. Repeat R31 in segment 2. Check one send.
        lease = self.lease
        lease.check()
        if not all(v.strip() for v in (operation_id, resource, operation)):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "empty operation field")
        signal = ReadOnlyCancelSignal.from_lease(lease, deadline_monotonic=deadline_monotonic)
        signal.check()
        request = deepcopy(request)
        key = digest_of(["external/v1", lease.tenant, lease.run_id, operation_id])
        cls = EffectClass.EXTERNAL_UNSAFE
        identity, stored = self._safe_request(
            {
                "operation_id": operation_id,
                "resource": resource,
                "operation": operation,
                "provider_idempotency_key": key,
                "request": request,
            },
            cls,
        )

        def invoke(attempt: int) -> EffectResult:
            ctx = DispatchContext(
                tenant=lease.tenant,
                run_id=lease.run_id,
                operation_id=operation_id,
                effect_key=key,
                provider_idempotency_key=key,
                resource=resource,
                operation=operation,
                input_identity_digest=identity,
                generation=lease.generation,
                attempt=attempt,
                deadline_monotonic=signal.deadline_monotonic,
                fencing_supported=gateway.supports_fencing,
            )
            result = ControlledDispatcher(gateway).dispatch(ctx, request, signal)
            return EffectResult(dict(result))

        with self.guard.step(f"operation:{operation_id}"):
            return self._live(key, cls, stored, identity, None, 0, controlled=invoke)

    def _live(
        self,
        key: str,
        safety_class: EffectClass,
        request: dict[str, Any],
        request_digest: str,
        call: Callable[[str], EffectResult] | None,
        reserve: int,
        *,
        controlled: Callable[[int], EffectResult] | None = None,
    ) -> Recorded:
        lease, store = self.lease, self.store
        if reserve > self.headroom():
            raise AgencoveryError(ErrorCode.BUDGET_EXCEEDED, lease.run_id)
        admit_effect(
            self.admission,
            EffectRequest(lease.run_id, key, safety_class, request_digest, reserve),
        )
        records = [
            r
            for r in lease.call(store.read_effects, lease.run_id, tenant=lease.tenant)
            if r.effect_key == key
        ]
        if safety_class in (EffectClass.EXTERNAL_UNSAFE, EffectClass.A2A_CALL):
            for rec in sorted(records, key=lambda r: -r.attempt):
                if rec.request_digest != request_digest or rec.safety_class != safety_class:
                    raise AgencoveryError(ErrorCode.OPERATION_CONFLICT, key)
                if rec.outcome == Outcome.OK or rec.decision == Decision.HAPPENED:
                    events = lease.call(store.read_events, lease.run_id, tenant=lease.tenant)
                    for event in reversed(events):
                        # Sample: O-7 says HAPPENED for R31 with a result. W3 gets that result.
                        answered = (
                            event.kind == EventKind.REVIEW_RESOLVED
                            and event.effect_key == key
                            and event.body.get("decision") == Decision.HAPPENED
                        )
                        if answered or (
                            (event.effect_key, event.attempt) == (key, rec.attempt)
                            and event.kind in (EventKind.EFFECT_RECEIPT, EventKind.EFFECT_RESOLVED)
                        ):
                            return self._load(
                                MemoEntry(
                                    key,
                                    rec.attempt,
                                    request_digest,
                                    rec.result_digest,
                                    event.body.get("result_payload_digest"),
                                    safety_class,
                                )
                            )
                    raise AgencoveryError(ErrorCode.EFFECT_OUTCOME_UNKNOWN, key)
                if rec.outcome != Outcome.ERROR and rec.decision != Decision.NOT_HAPPENED:
                    raise AgencoveryError(ErrorCode.EFFECT_OUTCOME_UNKNOWN, key)
        if safety_class in OPEN_ON_RAISE and any(r.state == EffectState.INTENT for r in records):
            # Sample: Lot 1 timed out and the intent is open. Book it again. Raise UNKNOWN.
            raise AgencoveryError(ErrorCode.EFFECT_OUTCOME_UNKNOWN, key)
        request_payload = self._put(request)
        attempt = max((r.attempt for r in records), default=0) + 1
        if controlled is not None:

            def call_controlled(_: str) -> EffectResult:
                return controlled(attempt)

            call = call_controlled
        if call is None:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "missing callback")
        try:
            lease.call(
                store.write_intent,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=key,
                attempt=attempt,
                safety_class=safety_class,
                request_digest=request_digest,
                request_payload_digest=request_payload,
                reserve_micro_usd=reserve,
            )
        except AgencoveryError as error:
            if error.code != ErrorCode.ALREADY_RECORDED:
                raise
            self._refresh()
            found = self.memo.get(key)
            if found is None or found.request_digest != request_digest:
                raise
            return self._load(found)
        return self._receipt(key, attempt, request_digest, safety_class, call)

    def _receipt(
        self,
        key: str,
        attempt: int,
        request_digest: str,
        safety_class: EffectClass,
        call: Callable[[str], EffectResult],
    ) -> Recorded:
        lease, store = self.lease, self.store
        done = EffectResult({})
        try:
            if lease.is_cancelled():
                raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, key)
            if safety_class in (
                EffectClass.EXTERNAL_UNSAFE,
                EffectClass.EXTERNAL_IDEMPOTENT,
                EffectClass.A2A_CALL,
            ):
                check = getattr(store, "check_dispatch", None)
                if check is not None:
                    lease.call(check, lease.run_id, lease.generation, tenant=lease.tenant)
                elif not lease.heartbeat_once():
                    lease.check()
                    raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "lease not verified")
                if lease.is_cancelled():
                    raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, key)
            out = call(key)
            lease.check()
            if not isinstance(out, EffectResult):
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "call result")
            done = out
            safe_result = self._safe_result(done.result)
            payload = self._put(safe_result)
            result_digest = payload
        except AgencoveryError as error:
            if error.code == ErrorCode.REDACTION_FAILED and safety_class in OPEN_ON_RAISE:
                raise
            if error.code == ErrorCode.STORE_UNAVAILABLE and safety_class in OPEN_ON_RAISE:
                raise
            billed = safety_class == EffectClass.MODEL_CALL and done.charge_micro_usd > 0
            if (
                safety_class in OPEN_ON_RAISE
                and not billed
                and not isinstance(error, DefiniteFailure)
            ):
                raise
            lease.call(
                store.write_receipt,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=key,
                attempt=attempt,
                outcome=Outcome.ERROR,
                error_class=type(error).__name__,
                result_digest=None,
                result_payload_digest=None,
                charge_micro_usd=done.charge_micro_usd,
            )
            raise
        except Exception as error:
            billed = safety_class == EffectClass.MODEL_CALL and done.charge_micro_usd > 0
            if (
                safety_class in OPEN_ON_RAISE
                and not billed
                and not isinstance(error, DefiniteFailure)
            ):
                # Sample: The unsafe write raises TimeoutError. No receipt. The intent stays open.
                raise
            lease.call(
                store.write_receipt,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=key,
                attempt=attempt,
                outcome=Outcome.ERROR,
                error_class=type(error).__name__,
                result_digest=None,
                result_payload_digest=None,
                charge_micro_usd=done.charge_micro_usd,
            )
            raise
        try:
            lease.call(
                store.write_receipt,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=key,
                attempt=attempt,
                outcome=Outcome.OK,
                error_class=None,
                result_digest=result_digest,
                result_payload_digest=payload,
                charge_micro_usd=done.charge_micro_usd,
                usage=done.usage,
            )
        except AgencoveryError as error:
            if error.code in (ErrorCode.STORE_UNAVAILABLE, ErrorCode.ALREADY_RECORDED):
                try:
                    recovered = self._reload_committed_receipt(
                        key, attempt, request_digest, safety_class
                    )
                except AgencoveryError:
                    recovered = None
                if recovered is not None:
                    return recovered
            raise
        self.memo[key] = MemoEntry(
            key, attempt, request_digest, result_digest, payload, safety_class
        )
        return Recorded(key, attempt, safe_result, result_digest, False)
