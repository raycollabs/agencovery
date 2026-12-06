from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from agencovery.model import (
    AgencoveryError,
    Decision,
    EffectClass,
    EffectRecord,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    Outcome,
    Reservation,
)
from agencovery.store.memory import _coerce, _count, _digest, _stored, _text
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import build_event, commit_event, fence, save_run
from agencovery.store.postgres.effect_util import (
    accepted,
    apply_decision,
    check_decision_input,
    check_new_attempt,
    committed_total,
    find_event,
    need_payload,
    repeat,
)
from agencovery.store.postgres.lifecycle import load_effects, save_effect


class EffectOps(Base):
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
    ) -> Event:
        # Sample: Write intent with key "lot-1". Get BAD_DIGEST. Use the digest of the key. Pass.
        _digest(effect_key, "effect_key")
        _digest(request_digest, "request_digest")
        if request_payload_digest is not None:
            _digest(request_payload_digest, "request_payload_digest")
        safety_class = _coerce(EffectClass, safety_class, "safety_class")
        _count(reserve_micro_usd, "reserve_micro_usd")
        _count(attempt, "attempt", 1)
        sent = _stored(
            {
                "safety_class": safety_class.value,
                "request_digest": request_digest,
                "request_payload_digest": request_payload_digest,
                "reserve_micro_usd": reserve_micro_usd,
            }
        )

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            effects = load_effects(tx, run_id)
            if (effect_key, attempt) in effects:
                stored = find_event(tx, run_id, EventKind.EFFECT_INTENT, effect_key, attempt)
                return repeat(stored, sent)
            need_payload(tx, tenant, request_payload_digest)
            check_new_attempt(effects, effect_key, attempt, safety_class)
            if committed_total(effects) + reserve_micro_usd > run["max_micro_usd"]:
                raise AgencoveryError(ErrorCode.BUDGET_EXCEEDED, run_id)
            event = build_event(
                tx,
                run,
                EventKind.EFFECT_INTENT,
                sent,
                effect_key=effect_key,
                attempt=attempt,
                payload_digest=request_payload_digest,
            )
            save_effect(
                tx,
                EffectRecord(
                    run_id,
                    effect_key,
                    attempt,
                    safety_class,
                    request_digest,
                    EffectState.INTENT,
                    reserve_micro_usd,
                    0,
                    Reservation.HELD,
                ),
            )
            run["totals_dirty"] = True
            commit_event(tx, run, event)
            save_run(tx, run)
            return event

        return self._run(work)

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
    ) -> Event:
        # Sample: Write receipt for a valid key with no intent. Raise RECEIPT_WITHOUT_INTENT.
        _digest(effect_key, "effect_key")
        for text in (result_digest, result_payload_digest):
            if text is not None:
                _digest(text, "digest")
        outcome = _coerce(Outcome, outcome, "outcome")
        _count(charge_micro_usd, "charge_micro_usd")
        _count(attempt, "attempt", 1)
        if error_class is not None:
            _text(error_class, "error_class")
        if usage is not None and not isinstance(usage, Mapping):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "usage")
        usage = None if usage is None else dict(usage)
        if any(type(v) is not int or v < 0 for v in (usage or {}).values()):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "usage")
        _stored({"error_class": error_class, "usage": usage})

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            effects = load_effects(tx, run_id)
            effect = effects.get((effect_key, attempt))
            if effect is None:
                raise AgencoveryError(ErrorCode.RECEIPT_WITHOUT_INTENT, effect_key)
            if effect.state != EffectState.INTENT:
                if effect.state == EffectState.RECEIPTED:
                    # Sample: OK receipt for B-77 attempt 1. Send ERROR. Get ALREADY_RECORDED.
                    stored = find_event(tx, run_id, EventKind.EFFECT_RECEIPT, effect_key, attempt)
                    return repeat(
                        stored,
                        {
                            "outcome": outcome.value,
                            "error_class": error_class,
                            "result_digest": result_digest,
                            "result_payload_digest": result_payload_digest,
                            "charge_micro_usd": charge_micro_usd,
                            "usage": usage,
                        },
                    )
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, effect_key)
            need_payload(tx, tenant, result_payload_digest)
            others = (e for (k, a), e in effects.items() if k == effect_key and a != attempt)
            if any(accepted(e) for e in others):
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, effect_key)
            released = outcome == Outcome.ERROR and charge_micro_usd == 0
            body = {
                "outcome": outcome.value,
                "error_class": error_class,
                "result_digest": result_digest,
                "result_payload_digest": result_payload_digest,
                "charge_micro_usd": charge_micro_usd,
                "over_reserve": charge_micro_usd > effect.reserved_micro_usd,
                "usage": usage,
            }
            event = build_event(
                tx,
                run,
                EventKind.EFFECT_RECEIPT,
                body,
                effect_key=effect_key,
                attempt=attempt,
                payload_digest=result_payload_digest,
            )
            save_effect(
                tx,
                replace(
                    effect,
                    state=EffectState.RECEIPTED,
                    charged_micro_usd=charge_micro_usd,
                    reservation=Reservation.RELEASED if released else Reservation.COMMITTED,
                    outcome=outcome,
                    result_digest=result_digest,
                ),
            )
            run["totals_dirty"] = True
            commit_event(tx, run, event)
            save_run(tx, run)
            return event

        return self._run(work)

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
    ) -> Event:
        # Sample: Resolve open model call as HELD_UNKNOWN. Reserve 40000 stays held in full.
        _digest(effect_key, "effect_key")
        decision = _coerce(Decision, decision, "decision")
        _count(attempt, "attempt", 1)
        check_decision_input(
            decision, actor, (evidence_digest, result_digest, result_payload_digest), result_digest
        )
        body: dict[str, Any] = {
            "decision": decision.value,
            "actor": actor,
            "evidence_digest": evidence_digest,
            "result_digest": result_digest,
            "result_payload_digest": result_payload_digest,
        }
        _stored(body)

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            effects = load_effects(tx, run_id)
            known = effects.get((effect_key, attempt))
            if known is not None and known.state == EffectState.RESOLVED:
                stored = find_event(tx, run_id, EventKind.EFFECT_RESOLVED, effect_key, attempt)
                return repeat(stored, body)
            need_payload(tx, tenant, result_payload_digest)
            event = build_event(
                tx,
                run,
                EventKind.EFFECT_RESOLVED,
                body,
                effect_key=effect_key,
                attempt=attempt,
                payload_digest=result_payload_digest,
            )
            apply_decision(tx, run, effects, effect_key, attempt, decision, result_digest)
            commit_event(tx, run, event)
            save_run(tx, run)
            return event

        return self._run(work)
