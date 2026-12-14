import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agencovery.engine.admission import AdmissionHook, EffectRequest, admit_effect
from agencovery.engine.fold import SUPERSEDED_NOTE, FoldView, MemoEntry, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import (
    AgencoveryError,
    DefiniteFailure,
    EffectClass,
    EffectState,
    ErrorCode,
    Outcome,
    canonical_json,
    digest_of,
    effect_key_for,
)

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
    ) -> None:
        # Sample: Make a runner for R-TRADE-0042 with a fold that holds lot 1. Lot 1 is in the memo.
        self.lease = lease
        self.admission = admission
        self.store = lease.store
        self.view = view or FoldView(lease.run_id)
        self.memo: dict[str, MemoEntry] = dict(self.view.memo)
        self.segment_start = self.view.segment_start_seq
        self.supersede: dict[str, int] = dict(self.view.supersede_generation)
        self._ordinal = 0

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
            self.memo = folded.memo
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
        request_digest = digest_of(request)
        name = self.step_name(step)
        key = self.key_for(name)
        entry = self.memo.get(key)
        if entry is not None and entry.request_digest == request_digest:
            if entry.safety_class == EffectClass.LOCAL_WRITE:
                call(key)
            return self._load(entry)
        if entry is not None:
            self._diverge(key)
            key = self.key_for(name)
        return self._live(key, safety_class, request, request_digest, call, reserve_micro_usd)

    def _live(
        self,
        key: str,
        safety_class: EffectClass,
        request: dict[str, Any],
        request_digest: str,
        call: Callable[[str], EffectResult],
        reserve: int,
    ) -> Recorded:
        lease, store = self.lease, self.store
        if reserve > self.headroom():
            raise AgencoveryError(ErrorCode.BUDGET_EXCEEDED, lease.run_id)
        admit_effect(
            self.admission,
            EffectRequest(lease.run_id, key, safety_class, request_digest, reserve),
        )
        request_payload = self._put(request)
        records = [
            r
            for r in lease.call(store.read_effects, lease.run_id, tenant=lease.tenant)
            if r.effect_key == key
        ]
        if safety_class in OPEN_ON_RAISE and any(r.state == EffectState.INTENT for r in records):
            # Sample: Lot 1 timed out and the intent is open. Book it again. Raise UNKNOWN.
            raise AgencoveryError(ErrorCode.EFFECT_OUTCOME_UNKNOWN, key)
        attempt = max((r.attempt for r in records), default=0) + 1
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
            out = call(key)
            if not isinstance(out, EffectResult):
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "call result")
            done = out
            payload = self._put(done.result)
            result_digest = payload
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
        self.memo[key] = MemoEntry(
            key, attempt, request_digest, result_digest, payload, safety_class
        )
        return Recorded(key, attempt, done.result, result_digest, False)
