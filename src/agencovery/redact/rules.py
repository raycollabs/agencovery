from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, NoReturn

from agencovery.model.errors import AgencoveryError, ErrorCode

RULE_VERSION = 2
MAX_DEPTH = 64
MAX_TEXT = 1_000_000
REDACTED = "[REDACTED]"
DEFAULT_KEYS = (
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "private_key",
    "access_key",
    "client_secret",
    "cookie",
)
DEFAULT_EXCEPTIONS = (
    "token_count",
    "max_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "input_tokens",
    "output_tokens",
)
NAME_RULE = re.compile(r"[A-Za-z0-9_-]{1,64}")
BEARER = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._~+/-]{6,})")
CONNECTION = re.compile(
    r"((?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{0,31}://[^/\s:@]{1,256}):([^@\s/]{1,256})@"
)
KEY_HEAD = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----")
KEY_TAIL = re.compile(r"-----END [A-Z ]{0,40}PRIVATE KEY-----")
WORDS = r"password|passwd|secret|token|api[_-]?key|access_key|private_key|client_secret"
COUNTS = r"(?![_-](?:count|usage|id|limit|budget)(?![A-Za-z0-9]))"
VALUE = r"""(["']?\s*[:=]\s*["']?)([^\s"']{6,})"""
KEYWORD = re.compile(
    r"(?i)(?<![A-Za-z0-9])((?:[A-Za-z0-9]{1,32}[_-]){0,3}(?:"
    + WORDS
    + r")"
    + COUNTS
    + r"(?:[_-][A-Za-z0-9]{1,32}){0,3})(?![A-Za-z0-9])"
    + VALUE
)
KEYWORD_CAMEL = re.compile(
    r"(?<=[a-z0-9])(Password|Secret|Token|ApiKey|AccessKey|PrivateKey)(?![A-Za-z0-9])" + VALUE
)
DIGEST_HEADER = re.compile(
    r"(?i)((?<![A-Za-z0-9])(?:proxy-)?authorization[\"']?[ \t]*+[:=][ \t]*+[\"']?"
    r"(?:digest|aws4-hmac-sha256)[ \t]+)(?!\[REDACTED\])([^\r\n]{6,})"
)
AUTH_HEADER = re.compile(
    r"(?i)((?<![A-Za-z0-9])(?:proxy-)?authorization[\"']?[ \t]*+[:=][ \t]*+[\"']?"
    r"(?:[A-Za-z]{1,16}[ \t]+)?+)(?!\[REDACTED\])([^\r\n\"']{6,})"
)
COOKIE_HEADER = re.compile(
    r"(?i)((?<![A-Za-z0-9])(?:set-)?cookie[\"']?[ \t]*+[:=][ \t]*+[\"']?)"
    r"(?!\[REDACTED\])([^\r\n\"']{6,})"
)
USAGE_WORDS = frozenset({"count", "usage", "id", "limit", "budget"})
SEPARATORS = re.compile(r"[^A-Za-z0-9]+")
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _strip_key_blocks(text: str) -> tuple[str, bool]:
    # Sample: A BEGIN line, a body and an END line become "[REDACTED]". One pass, no rescan.
    marker = "-----BEGIN "
    position = text.find(marker)
    if position < 0:
        return text, False
    parts: list[str] = []
    cursor = 0
    hit = False
    while position >= 0:
        head = KEY_HEAD.match(text, position)
        if head is None:
            position = text.find(marker, position + len(marker))
            continue
        hit = True
        parts.append(text[cursor:position])
        parts.append(REDACTED)
        match = KEY_TAIL.search(text, head.end())
        if match is None:
            cursor = len(text)
            break
        cursor = match.end()
        position = text.find(marker, cursor)
    parts.append(text[cursor:])
    return "".join(parts), hit


PROVIDER = re.compile(
    r"sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|xoxb-[A-Za-z0-9-]{10,}"
)


def _known_digest(value: str) -> str:
    # Sample: "acct-pin-778899" gives 32 hex characters. "acct-pin-000111" gives other characters.
    raw = hashlib.scrypt(
        value.encode("utf-8"), salt=b"agencovery-redactor-v1", n=2**14, r=8, p=1, dklen=16
    )
    return raw.hex()


def _norm(text: str) -> str:
    # Sample: "API_KEY" becomes "apikey". "max_tokens" becomes "maxtokens".
    return text.lower().replace("_", "").replace("-", "")


def _bad(detail: str) -> NoReturn:
    # Sample: Raise BAD_ARGUMENT with detail "mode". The detail holds no payload.
    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, detail)


def _check_text(value: str) -> None:
    # Sample: Check "B-77". Pass. Check a NUL. Raise BAD_ARGUMENT.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        _bad("text is not valid UTF-8")
    if "\x00" in value:
        _bad("text holds U+0000")


@dataclass(frozen=True)
class SecretRef:
    name: str

    def __post_init__(self) -> None:
        # Sample: SecretRef("broker-key") passes. SecretRef("bad name") raises BAD_ARGUMENT.
        if NAME_RULE.fullmatch(self.name) is None:
            _bad("secret handle")

    def __str__(self) -> str:
        # Sample: str(SecretRef("broker-key")) is "secretref:broker-key".
        return "secretref:" + self.name


class RuleRedactor:
    def __init__(
        self,
        *,
        mode: str = "redact",
        keys: tuple[str, ...] = DEFAULT_KEYS,
        exceptions: tuple[str, ...] = DEFAULT_EXCEPTIONS,
        known: frozenset[str] = frozenset(),
    ) -> None:
        # Sample: mode "warn" raises BAD_ARGUMENT. A known value of 5 characters does too.
        if mode not in {"redact", "refuse"}:
            _bad("mode")
        for item in known:
            if not isinstance(item, str) or len(item) < 6:
                _bad("known value")
        self._mode = mode
        self._keys = {_norm(item) for item in keys}
        self._labels: dict[str, str] = {}
        for item in keys:
            self._labels.setdefault(_norm(item), item.lower())
        self._exceptions = {_norm(item) for item in exceptions}
        self._known = tuple(sorted(known))

    def fingerprint(self) -> str:
        # Sample: Equal settings give one digest. Another known value gives another. No raw value.
        body = {
            "version": RULE_VERSION,
            "mode": self._mode,
            "keys": sorted(self._keys),
            "exceptions": sorted(self._exceptions),
            "known": sorted(_known_digest(item) for item in self._known),
        }
        text = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def redacting(self) -> RuleRedactor:
        # Sample: A refuse redactor gives a copy in redact mode with the same keys and known values.
        copy = RuleRedactor.__new__(RuleRedactor)
        copy.__dict__.update(self.__dict__)
        copy._mode = "redact"
        return copy

    def redact(self, value: Any) -> tuple[Any, list[str]]:
        # Sample: Redact {"api_key": "sample", "lots": 100}. The lots value stays 100.
        findings: list[str] = []
        budget = [0]
        result = self._walk(value, 0, findings, budget)
        unique = sorted(set(findings))
        if self._mode == "refuse" and unique:
            raise AgencoveryError(ErrorCode.SECRET_FINDING, ",".join(unique))
        return result, unique

    def _walk(self, value: Any, depth: int, findings: list[str], budget: list[int]) -> Any:
        # Sample: A dict nested 65 times raises BAD_ARGUMENT. A dict nested 64 times passes.
        if isinstance(value, SecretRef):
            return value
        if isinstance(value, str):
            return self._text(value, findings, budget)
        if value is None or isinstance(value, bool | int | float):
            return value
        if isinstance(value, dict):
            if depth >= MAX_DEPTH:
                _bad("nesting is too deep")
            output: dict[str, Any] = {}
            taken: dict[str, int] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    _bad("key is not text")
                _check_text(key)
                self._charge(len(key), budget)
                new_key = self._text(key, findings, [0])
                if new_key in output:
                    base = new_key
                    number = taken.get(base, 0) + 1
                    new_key = f"{base}#{number}"
                    while new_key in output:
                        number += 1
                        new_key = f"{base}#{number}"
                    taken[base] = number
                label = self._secret_key(key)
                if label is not None:
                    output[new_key] = REDACTED
                    findings.append("key:" + label)
                    continue
                output[new_key] = self._walk(item, depth + 1, findings, budget)
            return output
        if isinstance(value, list):
            if depth >= MAX_DEPTH:
                _bad("nesting is too deep")
            return [self._walk(item, depth + 1, findings, budget) for item in value]
        _bad(type(value).__name__)

    def _secret_key(self, key: str) -> str | None:
        # Sample: "x-api-key" gives "apikey". "reasoning_tokens" and "tokenizer" give None.
        if _norm(key) in self._exceptions:
            return None
        words = [word for word in SEPARATORS.split(CAMEL.sub("_", key)) if word]
        lowered = [word.lower() for word in words]
        for start in range(len(lowered)):
            for stop in range(start + 1, min(start + 4, len(lowered)) + 1):
                joined = "".join(lowered[start:stop])
                after = lowered[stop] if stop < len(lowered) else ""
                if stop - start == 1 and after in USAGE_WORDS:
                    continue
                if joined in self._keys:
                    return self._labels[joined]
        return None

    def _charge(self, count: int, budget: list[int]) -> None:
        # Sample: A text of 1000001 characters raises BAD_ARGUMENT. 1000000 passes.
        budget[0] += count
        if budget[0] > MAX_TEXT:
            _bad("text is too long")

    def _text(self, value: str, findings: list[str], budget: list[int]) -> str:
        # Sample: "Bearer sample-token" keeps "Bearer " and replaces the token.
        _check_text(value)
        self._charge(len(value), budget)
        updated = value
        for index, secret in enumerate(self._known, start=1):
            if secret in updated:
                updated = updated.replace(secret, REDACTED)
                findings.append(f"known:{index}")
        updated, bearer_hit = BEARER.subn(r"\1" + REDACTED, updated)
        if bearer_hit:
            findings.append("pattern:bearer")
        updated, key_hit = _strip_key_blocks(updated)
        if key_hit:
            findings.append("pattern:private_key_block")
        updated, conn_hit = CONNECTION.subn(r"\1:" + REDACTED + "@", updated)
        if conn_hit:
            findings.append("pattern:connection_password")
        updated, word_hit = KEYWORD.subn(r"\1\2" + REDACTED, updated)
        updated, camel_hit = KEYWORD_CAMEL.subn(r"\1\2" + REDACTED, updated)
        word_hit += camel_hit
        if word_hit:
            findings.append("pattern:keyword_secret")
        updated, digest_hit = DIGEST_HEADER.subn(r"\1" + REDACTED, updated)
        updated, header_hit = AUTH_HEADER.subn(r"\1" + REDACTED, updated)
        header_hit += digest_hit
        updated, cookie_hit = COOKIE_HEADER.subn(r"\1" + REDACTED, updated)
        if header_hit or cookie_hit:
            findings.append("pattern:auth_header")
        updated, provider_hit = PROVIDER.subn(REDACTED, updated)
        if provider_hit:
            findings.append("pattern:provider_key")
        return updated
