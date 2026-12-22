from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agencovery.model import (
    AgencoveryError,
    ErrorCode,
    SafePayload,
    digest_of,
)
from agencovery.redact.rules import REDACTED, RuleRedactor, SecretRef

DEFAULT_REQUIRED_REPLAY: frozenset[str] = frozenset()


def _normalize_for_identity(value: Any) -> Any:
    # Preserve business input differences while never embedding raw secret objects.
    if isinstance(value, SecretRef):
        return {"$secretRef": value.name}
    if isinstance(value, dict):
        return {k: _normalize_for_identity(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_normalize_for_identity(v) for v in value]
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        # Convert deterministically only for display? Digests forbid floats per model contract.
        raise AgencoveryError(ErrorCode.FLOAT_IN_HASHED_BODY, "float in identity payload")
    raise AgencoveryError(ErrorCode.UNSAFE_PAYLOAD, f"unclassifiable value {type(value).__name__}")


def _collect_secret_refs(value: Any, out: list[str]) -> None:
    if isinstance(value, SecretRef):
        out.append(value.name)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_secret_refs(v, out)
    elif isinstance(value, list):
        for v in value:
            _collect_secret_refs(v, out)


def _contains_redacted_sentinel(value: Any) -> bool:
    if isinstance(value, str):
        return REDACTED in value
    if isinstance(value, dict):
        return any(_contains_redacted_sentinel(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_redacted_sentinel(v) for v in value)
    return False


def _replace_secret_refs_for_storage(value: Any) -> Any:
    if isinstance(value, SecretRef):
        return str(value)
    if isinstance(value, dict):
        return {k: _replace_secret_refs_for_storage(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_secret_refs_for_storage(v) for v in value]
    return value


def _diff_paths(raw: Any, clean: Any, prefix: str, out: list[str]) -> None:
    if isinstance(raw, dict) and isinstance(clean, dict):
        for k, raw_v in raw.items():
            path = f"{prefix}.{k}"
            if k not in clean:
                out.append(path)
                continue
            clean_v = clean[k]
            if isinstance(raw_v, dict | list):
                _diff_paths(raw_v, clean_v, path, out)
            elif isinstance(raw_v, SecretRef):
                continue
            elif clean_v != raw_v:
                out.append(path)
    elif isinstance(raw, list) and isinstance(clean, list):
        for idx, (raw_v, clean_v) in enumerate(zip(raw, clean, strict=False)):
            _diff_paths(raw_v, clean_v, f"{prefix}[{idx}]", out)


@dataclass(frozen=True)
class PayloadPolicy:
    # Sample: Minimize request/result payloads before persistence; separate business identity from
    # redacted display.
    redactor: RuleRedactor = field(default_factory=RuleRedactor)
    approved_replay_fields: Mapping[str, frozenset[str]] = field(default_factory=dict)
    required_replay_fields: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def minimize_request(
        self, raw_request: Mapping[str, Any], *, operation_kind: str = "default"
    ) -> SafePayload:
        if not isinstance(raw_request, Mapping):
            raise AgencoveryError(ErrorCode.UNSAFE_PAYLOAD, "request must be a mapping")
        raw_dict = dict(raw_request)
        try:
            normalized = _normalize_for_identity(raw_dict)
            identity_digest = digest_of(normalized)
        except AgencoveryError as error:
            if error.code in (ErrorCode.UNSAFE_PAYLOAD, ErrorCode.FLOAT_IN_HASHED_BODY):
                raise
            raise AgencoveryError(ErrorCode.UNSAFE_PAYLOAD, error.detail) from error
        except Exception as error:
            raise AgencoveryError(
                ErrorCode.UNSAFE_PAYLOAD, f"unclassifiable request: {type(error).__name__}"
            ) from None

        secret_refs: list[str] = []
        _collect_secret_refs(raw_dict, secret_refs)

        try:
            redacted_raw, _findings = self.redactor.redacting().redact(raw_dict)
        except AgencoveryError as error:
            raise AgencoveryError(ErrorCode.UNSAFE_PAYLOAD, error.detail) from error

        paths: list[str] = []
        _diff_paths(raw_dict, redacted_raw, "$", paths)
        stored_body = _replace_secret_refs_for_storage(redacted_raw)
        if not isinstance(stored_body, dict):
            raise AgencoveryError(ErrorCode.UNSAFE_PAYLOAD, "redacted request must be mapping")

        approved = self.approved_replay_fields.get(operation_kind)
        if approved is None:
            replay_fields: dict[str, Any] = {}
        else:
            replay_fields = {k: stored_body[k] for k in sorted(approved) if k in stored_body}

        required = self.required_replay_fields.get(operation_kind, DEFAULT_REQUIRED_REPLAY)
        for req_key in sorted(required):
            if req_key not in replay_fields or _contains_redacted_sentinel(replay_fields[req_key]):
                raise AgencoveryError(
                    ErrorCode.UNSAFE_PAYLOAD,
                    f"required replay field {req_key!r} cannot be safely retained",
                )

        display_digest = digest_of(stored_body)
        return SafePayload(
            identity_digest=identity_digest,
            display_digest=display_digest,
            redacted_body=stored_body,
            replay_fields=replay_fields,
            redacted_paths=tuple(sorted(set(paths))),
            secret_refs=tuple(sorted(set(secret_refs))),
        )

    def minimize_result(self, raw_result: Any) -> SafePayload:
        # Used for results, probe evidence, and manual review records. Raises REDACTION_FAILED on
        # failure.
        try:
            if isinstance(raw_result, Mapping):
                as_obj: Any = dict(raw_result)
            else:
                as_obj = raw_result
            secret_refs: list[str] = []
            _collect_secret_refs(as_obj, secret_refs)
            redacted_raw, _findings = self.redactor.redacting().redact(as_obj)
            paths: list[str] = []
            _diff_paths(as_obj, redacted_raw, "$", paths)
            stored_body = _replace_secret_refs_for_storage(redacted_raw)
            body_map = stored_body if isinstance(stored_body, dict) else {"value": stored_body}
            display_digest = digest_of(body_map)
            return SafePayload(
                identity_digest=display_digest,
                display_digest=display_digest,
                redacted_body=body_map,
                replay_fields={},
                redacted_paths=tuple(sorted(set(paths))),
                secret_refs=tuple(sorted(set(secret_refs))),
            )
        except AgencoveryError as error:
            raise AgencoveryError(ErrorCode.REDACTION_FAILED, error.detail) from None
        except Exception as error:
            raise AgencoveryError(
                ErrorCode.REDACTION_FAILED, f"result sanitization failed: {type(error).__name__}"
            ) from None

    def redact_error_text(self, text: str) -> str:
        clean, _ = self.redactor.redacting().redact({"error": text})
        return str(clean["error"])

    def check_replay_safe(self, payload: SafePayload) -> dict[str, Any]:
        # Refuse to reconstruct a live request from masked placeholder values.
        if _contains_redacted_sentinel(dict(payload.replay_fields)):
            raise AgencoveryError(
                ErrorCode.UNSAFE_PAYLOAD,
                "cannot reconstruct live request from redacted placeholder",
            )
        return dict(payload.replay_fields)
