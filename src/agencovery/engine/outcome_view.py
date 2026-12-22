from __future__ import annotations

from agencovery.model import (
    Decision,
    EffectRecord,
    EffectState,
    Outcome,
    RecoveryAssessment,
    RecoveryOutcome,
    Reservation,
    RunView,
)


def assess_effect(
    run: RunView,
    effect: EffectRecord | None,
    *,
    operation_id: str | None = None,
    lost_ownership: bool = False,
    team_ref: str | None = None,
    session_ref: str | None = None,
    next_check_at: str | None = None,
) -> RecoveryAssessment:
    # Project SUCCEEDED / FAILED / UNKNOWN / PENDING / LOST_OWNERSHIP from durable evidence.
    # Never includes raw requests, credentials, or stack traces.
    if lost_ownership:
        return RecoveryAssessment(
            tenant_ref=run.tenant,
            run_id=run.run_id,
            operation_id=operation_id,
            effect_key=effect.effect_key if effect else None,
            attempt=effect.attempt if effect else None,
            generation=run.generation,
            evidence_revision=run.last_seq,
            outcome=RecoveryOutcome.LOST_OWNERSHIP,
            reason_code="STALE_GENERATION",
            safe_next_actions=("STOP_ATTEMPT", "AWAIT_SUCCESSOR"),
            reservation_state=effect.reservation if effect else None,
            receipt_ref=None,
            next_check_at=None,
            team_ref=team_ref,
            session_ref=session_ref,
        )
    if effect is None:
        return RecoveryAssessment(
            tenant_ref=run.tenant,
            run_id=run.run_id,
            operation_id=operation_id,
            generation=run.generation,
            evidence_revision=run.last_seq,
            outcome=RecoveryOutcome.PENDING,
            reason_code="NO_EFFECT_INTENT",
            safe_next_actions=("START_EFFECT",),
            team_ref=team_ref,
            session_ref=session_ref,
        )
    if effect.state == EffectState.RECEIPTED and effect.outcome == Outcome.OK:
        return RecoveryAssessment(
            tenant_ref=run.tenant,
            run_id=run.run_id,
            operation_id=operation_id,
            effect_key=effect.effect_key,
            attempt=effect.attempt,
            generation=run.generation,
            evidence_revision=run.last_seq,
            outcome=RecoveryOutcome.SUCCEEDED,
            reason_code="RECEIPT_CONFIRMED",
            safe_next_actions=("REUSE_RECEIPT", "CONTINUE"),
            reservation_state=effect.reservation,
            receipt_ref=effect.result_digest,
            next_check_at=None,
            team_ref=team_ref,
            session_ref=session_ref,
        )
    if effect.state == EffectState.RECEIPTED and effect.outcome == Outcome.ERROR:
        return RecoveryAssessment(
            tenant_ref=run.tenant,
            run_id=run.run_id,
            operation_id=operation_id,
            effect_key=effect.effect_key,
            attempt=effect.attempt,
            generation=run.generation,
            evidence_revision=run.last_seq,
            outcome=RecoveryOutcome.FAILED,
            reason_code="DEFINITE_FAILURE",
            safe_next_actions=("RETRY_BOUNDED",),
            reservation_state=effect.reservation,
            receipt_ref=effect.result_digest,
            next_check_at=next_check_at,
            team_ref=team_ref,
            session_ref=session_ref,
        )
    if effect.state == EffectState.RESOLVED:
        if effect.decision == Decision.HAPPENED:
            return RecoveryAssessment(
                tenant_ref=run.tenant,
                run_id=run.run_id,
                operation_id=operation_id,
                effect_key=effect.effect_key,
                attempt=effect.attempt,
                generation=run.generation,
                evidence_revision=run.last_seq,
                outcome=RecoveryOutcome.SUCCEEDED,
                reason_code="RESOLVED_HAPPENED",
                safe_next_actions=("REUSE_RECEIPT", "CONTINUE"),
                reservation_state=effect.reservation,
                receipt_ref=effect.result_digest,
                team_ref=team_ref,
                session_ref=session_ref,
            )
        if effect.decision == Decision.NOT_HAPPENED:
            return RecoveryAssessment(
                tenant_ref=run.tenant,
                run_id=run.run_id,
                operation_id=operation_id,
                effect_key=effect.effect_key,
                attempt=effect.attempt,
                generation=run.generation,
                evidence_revision=run.last_seq,
                outcome=RecoveryOutcome.FAILED,
                reason_code="RESOLVED_NOT_HAPPENED",
                safe_next_actions=("RETRY_BOUNDED",),
                reservation_state=effect.reservation,
                team_ref=team_ref,
                session_ref=session_ref,
            )
    actions = (
        ("HOLD_RESERVE", "NEEDS_REVIEW")
        if effect.reservation == Reservation.HELD_UNKNOWN
        else ("WAIT_RECONCILIATION", "PROBE_TARGET", "NEEDS_REVIEW")
    )
    return RecoveryAssessment(
        tenant_ref=run.tenant,
        run_id=run.run_id,
        operation_id=operation_id,
        effect_key=effect.effect_key,
        attempt=effect.attempt,
        generation=run.generation,
        evidence_revision=run.last_seq,
        outcome=RecoveryOutcome.UNKNOWN,
        reason_code="EFFECT_OUTCOME_UNKNOWN",
        safe_next_actions=actions,
        reservation_state=effect.reservation,
        receipt_ref=None,
        next_check_at=next_check_at,
        team_ref=team_ref,
        session_ref=session_ref,
    )
