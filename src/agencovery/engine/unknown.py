import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agencovery.engine.fold import FoldedEffect, FoldView
from agencovery.engine.group_rows import checked_answer
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.model import (
    AgencoveryError,
    Decision,
    EffectClass,
    ErrorCode,
    Event,
    EventKind,
    ProbeStatus,
    RunState,
    canonical_json,
    digest_of,
)
from agencovery.ports import Reconciler, RunStore

ENGINE_ACTOR = "agencovery-engine"
REVIEW_RETRIES = 2


@dataclass(frozen=True)
class UnknownPolicy:
    hold: frozenset[EffectClass] = frozenset()
    require_definitive_not_found: bool = True


@dataclass(frozen=True)
class UnknownOutcome:
    resolved: tuple[str, ...] = ()
    review_key: str | None = None
    review_code: ErrorCode | None = None


def _request_of(lease: LeaseKeeper, effect: FoldedEffect) -> dict[str, Any]:
    if effect.request_payload_digest is None:
        return {}
    data = lease.call(lease.store.get_payload, effect.request_payload_digest, tenant=lease.tenant)
    found = json.loads(data)
    return found if isinstance(found, dict) else {}


def _settle(
    lease: LeaseKeeper,
    effect: FoldedEffect,
    decision: Decision,
    *,
    result: dict[str, Any] | None = None,
    actor: str = ENGINE_ACTOR,
    payload_policy: PayloadPolicy | None = None,
) -> None:
    digest = payload = None
    if result is not None:
        clean = dict((payload_policy or PayloadPolicy()).minimize_result(result).redacted_body)
        data = canonical_json(clean)
        payload = lease.call(lease.store.put_payload, tenant=lease.tenant, data=data)
        digest = payload
    lease.call(
        lease.store.write_resolved,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        effect_key=effect.key,
        attempt=effect.attempt,
        decision=decision,
        actor=actor,
        evidence_digest=None,
        result_digest=digest,
        result_payload_digest=payload,
    )


def _review(lease: LeaseKeeper, effect: FoldedEffect, code: ErrorCode) -> UnknownOutcome:
    lease.call(
        lease.store.mark_review,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        effect_key=effect.key,
        code=code,
    )
    return UnknownOutcome(review_key=effect.key, review_code=code)


def _headroom(lease: LeaseKeeper) -> int:
    run = lease.call(lease.store.get_run, lease.run_id, tenant=lease.tenant)
    return run.max_micro_usd - run.reserved_micro_usd - run.charged_micro_usd


def _unsafe(
    lease: LeaseKeeper,
    effect: FoldedEffect,
    reconciler: Reconciler | None,
    policy: UnknownPolicy,
    payload_policy: PayloadPolicy | None = None,
) -> tuple[Decision, dict[str, Any] | None] | None:
    # Sample: Open email E-9. The probe finds it. Get HAPPENED with the probe result.
    if reconciler is None:
        return None
    request = _request_of(lease, effect)
    try:
        probe = reconciler.probe(effect.key, request)
    except AgencoveryError:
        raise
    except Exception:
        return None
    if probe.status == ProbeStatus.FOUND:
        try:
            raw = dict(checked_answer(request, probe.result))
        except AgencoveryError:
            return None
        if payload_policy is not None:
            try:
                raw = dict(payload_policy.minimize_result(raw).redacted_body)
            except AgencoveryError:
                return None
        return Decision.HAPPENED, raw
    if probe.status == ProbeStatus.NOT_FOUND:
        if probe.result.get("definitive") is False or (
            policy.require_definitive_not_found and probe.result.get("definitive") is not True
        ):
            return None
        return Decision.NOT_HAPPENED, None
    return None


def resolve_open_intents(
    lease: LeaseKeeper,
    view: FoldView,
    policy: UnknownPolicy | None = None,
    reconciler: Reconciler | None = None,
    payload_policy: PayloadPolicy | None = None,
) -> UnknownOutcome:
    # Sample: Crash in a model call that reserved 40000. Mark HELD_UNKNOWN. The reserve stays held.
    # Sample: Same crash with a cap of 60000. No room for a retry. NEEDS_REVIEW MODEL_CALL_UNKNOWN.
    # Sample: Crash in the booking of lot 1. Resolve NOT_HAPPENED. The retry keeps the same key.
    # Sample: Crash in an email with no probe. NEEDS_REVIEW EFFECT_OUTCOME_UNKNOWN.
    policy = policy or UnknownPolicy()
    payload_policy = payload_policy or PayloadPolicy()
    done: list[str] = []
    for effect in view.open_intents:
        lease.check()
        cls = effect.safety_class
        holdable = cls in (
            EffectClass.MODEL_CALL,
            EffectClass.EXTERNAL_IDEMPOTENT,
            EffectClass.EXTERNAL_UNSAFE,
            EffectClass.A2A_CALL,
        )
        held = holdable and cls in policy.hold and effect.key not in view.continued
        actor = view.continued_by.get(effect.key) or ENGINE_ACTOR
        if cls == EffectClass.MODEL_CALL:
            if held or effect.reserve_micro_usd > _headroom(lease):
                return _review(lease, effect, ErrorCode.MODEL_CALL_UNKNOWN)
            _settle(
                lease, effect, Decision.HELD_UNKNOWN, actor=actor, payload_policy=payload_policy
            )
        elif (
            cls in (EffectClass.EXTERNAL_UNSAFE, EffectClass.A2A_CALL)
            and effect.key not in view.continued
        ):
            found = None if held else _unsafe(lease, effect, reconciler, policy, payload_policy)
            if found is None:
                return _review(lease, effect, ErrorCode.EFFECT_OUTCOME_UNKNOWN)
            _settle(
                lease,
                effect,
                found[0],
                result=found[1],
                actor=actor,
                payload_policy=payload_policy,
            )
        elif held:
            return _review(lease, effect, ErrorCode.EFFECT_OUTCOME_UNKNOWN)
        else:
            _settle(
                lease, effect, Decision.NOT_HAPPENED, actor=actor, payload_policy=payload_policy
            )
        done.append(effect.key)
    return UnknownOutcome(resolved=tuple(done))


def _review_seq(store: RunStore, run_id: str, tenant: str, effect_key: str) -> int:
    marks = [
        e.seq
        for e in store.read_events(run_id, tenant=tenant)
        if e.kind == EventKind.NEEDS_REVIEW and e.effect_key == effect_key
    ]
    if not marks:
        raise AgencoveryError(ErrorCode.NOT_FOUND, effect_key)
    return max(marks)


def check_answer(
    store: RunStore, *, tenant: str, run_id: str, effect_key: str, result: dict[str, Any] | None
) -> dict[str, Any] | None:
    # Sample: O-7 answers for a group of 500 rows with 499 results. Raise BAD_ARGUMENT.
    digests = [
        e.body.get("request_payload_digest")
        for e in store.read_events(run_id, tenant=tenant)
        if e.kind == EventKind.EFFECT_INTENT and e.effect_key == effect_key
    ]
    if not digests or digests[-1] is None:
        return result
    try:
        request = json.loads(store.get_payload(digests[-1], tenant=tenant))
    except AgencoveryError as error:
        if error.code not in (ErrorCode.NOT_FOUND, ErrorCode.PAYLOAD_PURGED):
            raise
        return result
    if not isinstance(request, dict):
        return result
    checked: dict[str, Any] | None = checked_answer(request, result)
    return checked


def resolve_review(
    store: RunStore,
    *,
    tenant: str,
    run_id: str,
    effect_key: str,
    decision: Decision,
    actor: str,
    evidence_digest: str | None = None,
    result: dict[str, Any] | None = None,
    stop_state: RunState = RunState.FAILED,
    review_seq: int | None = None,
    payload_policy: PayloadPolicy | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Event:
    # Sample: Operator O-7 settles booking B-77 as HAPPENED with a result. The run is PENDING.
    # Sample: Requester U-ANA settles the same review. Raise PERMISSION_DENIED. Nothing changes.
    # Sample: O-7 sends the same call again with the same review seq. Get the first event.
    run = store.get_run(run_id, tenant=tenant)
    if actor in (run.requester, run.principal):
        raise AgencoveryError(ErrorCode.PERMISSION_DENIED, "actor")
    if review_seq is None:
        review_seq = _review_seq(store, run_id, tenant, effect_key)
    if decision == Decision.HAPPENED:
        result = check_answer(
            store, tenant=tenant, run_id=run_id, effect_key=effect_key, result=result
        )
    digest = payload = None
    if result is not None:
        clean = dict((payload_policy or PayloadPolicy()).minimize_result(result).redacted_body)
        data = canonical_json(clean)
        digest = digest_of(clean)
        payload = store.put_payload(tenant=tenant, data=data)
    tries = 0
    while True:
        try:
            return store.resolve_review(
                run_id,
                tenant=tenant,
                effect_key=effect_key,
                decision=decision,
                actor=actor,
                evidence_digest=evidence_digest,
                result_digest=digest,
                result_payload_digest=payload,
                stop_state=stop_state,
                review_seq=review_seq,
            )
        except AgencoveryError as error:
            if error.code != ErrorCode.STORE_UNAVAILABLE or tries >= REVIEW_RETRIES:
                raise
            tries += 1
            sleep(0.05 * tries)
