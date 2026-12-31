from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from agencovery.model import AgencoveryError, DefiniteFailure, ErrorCode

OPERATION = "send_group"
MAX_KEY = 128
MAX_STATE = 32
MAX_REASON = 200
BAD_CHARACTERS = re.compile("[\x00\ud800-\udfff]")


class GroupState(StrEnum):
    CONFIRMED = "CONFIRMED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    DENIED = "DENIED"


class GroupDenied(DefiniteFailure):
    # Sample: The target refuses all 500 rows. Raise this. The receipt is DENIED. Do not retry.
    pass


def _text(value: Any, limit: int) -> str:
    # Sample: "a", NUL and "b" with limit 200 give "a", U+FFFD and "b". None gives "".
    return BAD_CHARACTERS.sub("\ufffd", str(value or ""))[:limit]


def keys_of(rows: Any) -> list[str] | None:
    # Sample: Rows T-1 and T-2 give ["T-1", "T-2"]. A row with no key gives None.
    if not isinstance(rows, list | tuple):
        return None
    keys = [row.get("key") if isinstance(row, Mapping) else None for row in rows]
    found = [key for key in keys if isinstance(key, str) and 0 < len(key) <= MAX_KEY]
    return found if len(found) == len(keys) else None


def denied(reason: Any) -> dict[str, Any]:
    # Sample: Reason "account is closed" gives {"group": "DENIED", "reason": "account is closed"}.
    return {"group": GroupState.DENIED.value, "reason": _text(reason, MAX_REASON)}


def confirmed(body: Any, wanted: Sequence[str]) -> dict[str, Any] | None:
    # Sample: 500 keys and 500 results in another order. Get the results in the order of the keys.
    # Sample: 500 keys and 499 results. Get None.
    rows = body.get("rows") if isinstance(body, Mapping) else None
    keys = keys_of(rows)
    if rows is None or keys is None or len(keys) != len(wanted) or set(keys) != set(wanted):
        return None
    if any(not isinstance(r.get("state"), str) or not r["state"].strip() for r in rows):
        return None
    by_key = {
        row["key"]: {
            "key": row["key"],
            "state": _text(row["state"], MAX_STATE),
            "reason": _text(row.get("reason"), MAX_REASON),
        }
        for row in rows
    }
    return {"group": GroupState.CONFIRMED.value, "rows": [by_key[key] for key in wanted]}


def group_keys(request: Mapping[str, Any]) -> list[str] | None:
    # Sample: The saved request of a group with 500 rows gives 500 keys. An email gives None.
    sent = request.get("request")
    if request.get("operation") != OPERATION or not isinstance(sent, Mapping):
        return None
    return keys_of(sent.get("rows")) or None


def checked_answer(request: Mapping[str, Any], answer: Any) -> Any:
    # Sample: The group has 500 rows and the answer has 499. Raise BAD_ARGUMENT.
    # Sample: The request is an email. Get the answer with no change.
    wanted = group_keys(request)
    if wanted is None:
        return answer
    if isinstance(answer, Mapping) and answer.get("group") == GroupState.DENIED.value:
        return denied(answer.get("reason"))
    found = confirmed(answer, wanted)
    if found is None:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "the answer needs a result for each row")
    return found
