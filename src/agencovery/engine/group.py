from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from agencovery.engine.dispatch import DispatchOutcomeUnknown
from agencovery.engine.effects import EffectRunner
from agencovery.model import (
    AgencoveryError,
    DefiniteFailure,
    DispatchContext,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
)
from agencovery.ports import Reconciler
from agencovery.ports.dispatch import CancellationSignal, DispatchGateway

OPERATION = "send_group"
MAX_ROWS = 1000
MAX_KEY = 128
MAX_STATE = 32
MAX_REASON = 200


class GroupState(StrEnum):
    CONFIRMED = "CONFIRMED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    DENIED = "DENIED"


class GroupDenied(DefiniteFailure):
    # Sample: The target refuses all 500 rows. Raise this. The receipt is DENIED. Do not retry.
    pass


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


def _keys(rows: Any) -> list[str] | None:
    # Sample: Rows T-1 and T-2 give ["T-1", "T-2"]. A row with no key gives None.
    if not isinstance(rows, list):
        return None
    keys = [row.get("key") if isinstance(row, Mapping) else None for row in rows]
    found = [key for key in keys if isinstance(key, str) and 0 < len(key) <= MAX_KEY]
    return found if len(found) == len(keys) else None


def _confirmed(body: Any, wanted: Sequence[str]) -> dict[str, Any] | None:
    # Sample: 500 keys and 500 results in another order. Get the results in the order of the keys.
    # Sample: 500 keys and 499 results. Get None.
    rows = body.get("rows") if isinstance(body, Mapping) else None
    keys = _keys(list(rows)) if isinstance(rows, list | tuple) else None
    if rows is None or keys is None or len(keys) != len(wanted) or set(keys) != set(wanted):
        return None
    if any(not isinstance(r.get("state"), str) or not r["state"].strip() for r in rows):
        return None
    by_key = {
        row["key"]: {
            "key": row["key"],
            "state": row["state"][:MAX_STATE],
            "reason": str(row.get("reason") or "")[:MAX_REASON],
        }
        for row in rows
    }
    return {"group": GroupState.CONFIRMED.value, "rows": [by_key[key] for key in wanted]}


def _denied(error: GroupDenied) -> dict[str, Any]:
    return {"group": GroupState.DENIED.value, "reason": str(error)[:MAX_REASON]}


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
            return _denied(error)
        except (AgencoveryError, DefiniteFailure):
            raise
        except Exception as error:
            raise DispatchOutcomeUnknown(type(error).__name__) from error
        found = _confirmed(body, self._wanted)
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
            return ProbeResult(ProbeStatus.FOUND, _denied(error))
        if request.get("operation") != OPERATION or answer.status != ProbeStatus.FOUND:
            return answer
        sent = request.get("request")
        wanted = _keys(sent.get("rows")) if isinstance(sent, dict) else None
        found = _confirmed(answer.result, wanted) if wanted else None
        if found is None:
            return ProbeResult(ProbeStatus.UNKNOWN)
        return ProbeResult(ProbeStatus.FOUND, found)


def _check_rows(runner: EffectRunner, rows: list[dict[str, Any]]) -> list[str]:
    # Sample: T-0000001 is in the group two times. Raise BAD_ARGUMENT before the send.
    if not 0 < len(rows) <= MAX_ROWS:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "group size")
    keys = _keys(rows)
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
    found = _confirmed(body, keys)
    if found is None:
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
