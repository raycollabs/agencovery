from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agencovery.engine.dispatch import DispatchOutcomeUnknown
from agencovery.engine.effects import EffectRunner
from agencovery.engine.group_rows import (
    OPERATION,
    GroupDenied,
    GroupState,
    checked_answer,
    confirmed,
    denied,
    keys_of,
)
from agencovery.model import (
    AgencoveryError,
    DefiniteFailure,
    DispatchContext,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
    RunState,
)
from agencovery.ports import Reconciler
from agencovery.ports.dispatch import CancellationSignal, DispatchGateway

MAX_ROWS = 1000

__all__ = [
    "MAX_ROWS",
    "GroupDenied",
    "GroupReceipt",
    "GroupReconciler",
    "GroupState",
    "RowResult",
    "send_group",
]


@dataclass(frozen=True)
class RowResult:
    # Sample: Row T-0000007 has state REJECTED and reason "quantity must be more than 0".
    key: str
    state: str
    reason: str = ""


@dataclass(frozen=True)
class GroupReceipt:
    effect_key: str
    target: str
    state: GroupState
    rows: tuple[RowResult, ...] = ()
    reason: str = ""
    receipt_digest: str | None = None

    def counts(self) -> dict[str, int]:
        # Sample: 499 rows are BOOKED and 1 is REJECTED. Get {"BOOKED": 499, "REJECTED": 1}.
        return dict(Counter(row.state for row in self.rows))


class _GroupGateway:
    def __init__(self, inner: DispatchGateway, wanted: Sequence[str]) -> None:
        self._inner = inner
        self._wanted = wanted

    @property
    def supports_fencing(self) -> bool:
        return self._inner.supports_fencing

    def send(
        self, ctx: DispatchContext, request: Mapping[str, Any], cancel: CancellationSignal
    ) -> Mapping[str, Any]:
        # Sample: The target books 500 rows and replies with 499. Raise UNKNOWN. Save no receipt.
        try:
            body = self._inner.send(ctx, request, cancel)
        except GroupDenied as error:
            return denied(error)
        except (AgencoveryError, DefiniteFailure):
            raise
        except Exception as error:
            raise DispatchOutcomeUnknown(type(error).__name__) from error
        found = confirmed(body, self._wanted)
        if found is None:
            raise DispatchOutcomeUnknown("incomplete group reply")
        return found


class GroupReconciler:
    def __init__(self, inner: Reconciler) -> None:
        # Sample: Wrap the ledger probe. A proof with 499 of 500 rows becomes UNKNOWN.
        self._inner = inner

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        try:
            answer = self._inner.probe(effect_key, request)
        except GroupDenied as error:
            return ProbeResult(ProbeStatus.FOUND, denied(error))
        if answer.status != ProbeStatus.FOUND:
            return answer
        try:
            found = checked_answer(request, answer.result)
        except AgencoveryError:
            return ProbeResult(ProbeStatus.UNKNOWN)
        return answer if found is answer.result else ProbeResult(ProbeStatus.FOUND, found)


def _check_rows(runner: EffectRunner, rows: list[dict[str, Any]]) -> list[str]:
    # Sample: T-0000001 is in the group two times. Raise BAD_ARGUMENT before the send.
    if not 0 < len(rows) <= MAX_ROWS:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "group size")
    keys = keys_of(rows)
    if keys is None:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "row key")
    if len(set(keys)) != len(keys):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "row key is not unique")
    if runner.payload_policy.redactor.redacting().redact({"keys": keys})[0]["keys"] != keys:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "row key looks like a secret")
    return keys


def send_group(
    runner: EffectRunner,
    *,
    effect_key: str,
    target: str,
    rows: Sequence[Mapping[str, Any]],
    gateway: DispatchGateway,
    deadline_monotonic: float | None = None,
) -> GroupReceipt:
    # Sample: Send 500 trades with bad row 7. Get CONFIRMED with 499 BOOKED and 1 REJECTED.
    # Sample: Send the same group again after a restart. Get the stored receipt. No second send.
    # Sample: The receipt is lost. Get NEEDS_REVIEW. The next worker asks the target for proof.
    group = [dict(row) for row in rows]
    keys = _check_rows(runner, group)
    try:
        recorded = runner.run_external(
            operation_id=effect_key,
            resource=target,
            operation=OPERATION,
            request={"effect_key": effect_key, "rows": group},
            gateway=_GroupGateway(gateway, keys),
            deadline_monotonic=deadline_monotonic,
        )
    except AgencoveryError as error:
        if error.code != ErrorCode.EFFECT_OUTCOME_UNKNOWN:
            raise
        return GroupReceipt(
            effect_key, target, GroupState.NEEDS_REVIEW, reason="the result is not known"
        )
    body = recorded.result or {}
    if body.get("group") == GroupState.DENIED.value:
        return GroupReceipt(
            effect_key,
            target,
            GroupState.DENIED,
            reason=str(body.get("reason", "")),
            receipt_digest=recorded.result_digest,
        )
    found = confirmed(body, keys)
    if found is None:
        # Sample: Another tool saved an answer with no rows. The run goes to NEEDS_REVIEW.
        lease = runner.lease
        if lease.call(lease.store.get_run, lease.run_id, tenant=lease.tenant).state == (
            RunState.RUNNING
        ):
            lease.call(
                lease.store.mark_review,
                lease.run_id,
                lease.generation,
                tenant=lease.tenant,
                effect_key=recorded.effect_key,
                code=ErrorCode.EFFECT_OUTCOME_UNKNOWN,
            )
        return GroupReceipt(
            effect_key, target, GroupState.NEEDS_REVIEW, reason="the row results are not complete"
        )
    return GroupReceipt(
        effect_key,
        target,
        GroupState.CONFIRMED,
        tuple(RowResult(**row) for row in found["rows"]),
        receipt_digest=recorded.result_digest,
    )
