import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from agencovery.model.errors import AgencoveryError, ErrorCode

DIGEST_PATTERN = re.compile(r"[a-f0-9]{64}")
EVENT_VERSION = 1


MAX_DEPTH = 64
EVENT_EXTRA_LEVELS = 2
INT_MIN = -(2**63)
INT_MAX = 2**63 - 1


def _text(value: str) -> None:
    # Sample: Check text with a lone surrogate or U+0000. Raise BAD_ARGUMENT. Check "ok". Pass.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "text is not valid UTF-8") from None
    if "\x00" in value:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "text holds U+0000")


def _check(value: Any, depth: int = 0, limit: int = MAX_DEPTH) -> None:
    if isinstance(value, float):
        raise AgencoveryError(ErrorCode.FLOAT_IN_HASHED_BODY)
    if isinstance(value, dict | list | tuple):
        if depth >= limit:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "nesting is too deep")
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, item in items:
            if isinstance(value, dict):
                if not isinstance(key, str):
                    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "key is not text")
                _text(key)
            _check(item, depth + 1, limit)
    elif isinstance(value, str):
        _text(value)
    elif isinstance(value, int):
        if not INT_MIN <= value <= INT_MAX:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "integer is out of range")
    elif value is not None and not isinstance(value, bool):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, type(value).__name__)


def _canonical_json_levels(value: Any, extra_levels: int) -> bytes:
    # Sample: Encode 66 levels with extra_levels 2. Pass. Encode 67 levels. Get BAD_ARGUMENT.
    _check(value, 0, MAX_DEPTH + extra_levels)
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def canonical_json(value: Any) -> bytes:
    # Sample: Encode {"b": 1, "a": "x"}. Get sorted keys. Encode 1.5. Get FLOAT_IN_HASHED_BODY.
    # Sample: Encode a body of 64 levels. Pass. Encode 65 levels. Get BAD_ARGUMENT.
    return _canonical_json_levels(value, 0)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload_address(data: bytes, key: bytes | None = None) -> str:
    # Sample: Address b"DR-7" with no key. Get its SHA-256 hex.
    # Sample: Address b"DR-7" with the key of T-ACME. Get the HMAC-SHA-256 hex.
    if key is None:
        return sha256_hex(data)
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def digest_of(value: Any) -> str:
    return sha256_hex(canonical_json(value))


def is_digest(text: object) -> bool:
    return isinstance(text, str) and DIGEST_PATTERN.fullmatch(text) is not None


def require_digest(text: object) -> str:
    # Sample: Check "abc". Raise BAD_DIGEST. Check 64 hex characters. Return the text.
    if not isinstance(text, str) or not is_digest(text):
        raise AgencoveryError(ErrorCode.BAD_DIGEST)
    return text


def rfc3339(moment: datetime) -> str:
    # Sample: Format 2026-12-04 10:00:00 UTC. Get "2026-12-04T10:00:00.000000Z".
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_rfc3339(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def first_prev_digest(run_id: str) -> str:
    return digest_of(run_id)


def event_digest(
    *,
    run_id: str,
    seq: int,
    generation: int,
    kind: str,
    at: str,
    effect_key: str | None,
    attempt: int | None,
    body: Mapping[str, Any],
    payload_digest: str | None,
    prev_digest: str,
    v: int = EVENT_VERSION,
) -> str:
    # Sample: Digest event 1 of R-TRADE-0042 with the run ID digest as prev_digest. Get 64 hex.
    if not isinstance(body, dict):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "body")
    return sha256_hex(
        _canonical_json_levels(
            {
                "v": v,
                "run_id": run_id,
                "seq": seq,
                "generation": generation,
                "kind": kind,
                "at": at,
                "effect_key": effect_key,
                "attempt": attempt,
                "body": body,
                "payload_digest": payload_digest,
                "prev_digest": prev_digest,
            },
            EVENT_EXTRA_LEVELS,
        )
    )


def segment_root(event_digests: list[str]) -> str:
    return digest_of(event_digests)


def effect_key_for(run_id: str, segment_start_seq: int, step: str) -> str:
    # Sample: Key for R-TRADE-0042, segment 0, step "turn-3/tool-1". Same input gives same key.
    return digest_of([run_id, segment_start_seq, step])
