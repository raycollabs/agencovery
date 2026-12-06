from __future__ import annotations

import copy
import inspect
import time
from typing import Any

from agencovery.model.digest import digest_of
from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.ports.others import Redactor
from agencovery.redact.rules import RuleRedactor, SecretRef

BOOKING = "100 shares of S-TRADE-CASH for booking B-77"
FAKE_KEY = "FAKE-" + "sk-" + "test-123456789"


def code_of(func: object) -> AgencoveryError | None:
    # Sample: Call a function that raises BAD_ARGUMENT. Return that error.
    try:
        func()  # type: ignore[operator]
    except AgencoveryError as exc:
        return exc
    return None


class RedactKeys:
    def test_secret_in_tool_args_redacted_before_write(self) -> None:
        # Sample: api_key holds a fake key. lots stays 100. The key value is [REDACTED].
        tool = RuleRedactor()
        result, findings = tool.redact(
            {"tool": "broker.book", "api_key": FAKE_KEY, "lots": 100, "note": "B-77 buy 100 shares"}
        )
        assert result["api_key"] == "[REDACTED]"
        assert result["lots"] == 100
        assert result["note"] == "B-77 buy 100 shares"
        assert findings == ["key:api_key"]
        assert FAKE_KEY not in str(findings)

    def test_key_match_is_case_insensitive(self) -> None:
        # Sample: API_KEY and Password become [REDACTED].
        tool = RuleRedactor()
        result, findings = tool.redact({"API_KEY": FAKE_KEY, "Password": "sample"})
        assert result == {"API_KEY": "[REDACTED]", "Password": "[REDACTED]"}
        assert findings == ["key:api_key", "key:password"]

    def test_token_count_is_not_redacted(self) -> None:
        # Sample: max_tokens 100 and token_count 2 stay. No finding is recorded.
        tool = RuleRedactor()
        body = {"max_tokens": 100, "token_count": 2}
        result, findings = tool.redact(body)
        assert result == body
        assert findings == []


class RedactText:
    def test_bearer_value_is_redacted(self) -> None:
        # Sample: "Authorization: Bearer " stays. The token value becomes [REDACTED].
        tool = RuleRedactor()
        token = "FAKE-" + "abc123xyz"
        result, findings = tool.redact("Authorization: Bearer " + token)
        assert result == "Authorization: Bearer [REDACTED]"
        assert findings == ["pattern:bearer"]
        assert token not in result

    def test_private_key_block_is_redacted(self) -> None:
        # Sample: A BEGIN PRIVATE KEY header gives one private_key_block finding.
        tool = RuleRedactor()
        header = "-----BEGIN " + "RSA " + "PRIVATE KEY-----"
        result, findings = tool.redact("block " + header)
        assert findings == ["pattern:private_key_block"]
        assert "PRIVATE KEY" not in result

    def test_connection_string_password_is_redacted(self) -> None:
        # Sample: postgres://app:secret@db/t keeps app and db. The password is [REDACTED].
        tool = RuleRedactor()
        hidden = "FAKE-pw"
        result, findings = tool.redact("postgres://app:" + hidden + "@db/t")
        assert result == "postgres://app:[REDACTED]@db/t"
        assert findings == ["pattern:connection_password"]
        assert hidden not in result

    def test_provider_key_shapes_are_redacted(self) -> None:
        # Sample: Four prefixes built at run time each give pattern:provider_key.
        tool = RuleRedactor()
        shapes = [
            "sk-" + ("a" * 20),
            "AKIA" + ("A" * 16),
            "ghp_" + ("b" * 30),
            "xoxb-" + ("c" * 10),
        ]
        for shape in shapes:
            result, findings = tool.redact("key " + shape)
            assert findings == ["pattern:provider_key"]
            assert shape not in result

    def test_business_text_is_not_redacted(self) -> None:
        # Sample: The B-77 sentence stays. A spec_digest of 64 hex characters stays.
        tool = RuleRedactor()
        result, findings = tool.redact(BOOKING)
        assert result == BOOKING
        assert findings == []
        body = {"spec_digest": "ab" * 32, "lots": 100}
        assert tool.redact(body) == (body, [])


class KnownValues:
    def test_known_value_inside_long_text_is_redacted(self) -> None:
        # Sample: A known value inside "B-77 buy ..." becomes [REDACTED]. The finding is known:1.
        secret = "broker-" + "secret"
        tool = RuleRedactor(known=frozenset({secret}))
        result, findings = tool.redact("B-77 buy " + secret + " for T-ACME")
        assert result == "B-77 buy [REDACTED] for T-ACME"
        assert findings == ["known:1"]
        assert secret not in result

    def test_short_known_value_is_refused(self) -> None:
        # Sample: A known value of 5 characters raises BAD_ARGUMENT at construction.
        error = code_of(lambda: RuleRedactor(known=frozenset({"short"})))
        assert error is not None
        assert error.code == ErrorCode.BAD_ARGUMENT


class Handles:
    def test_secret_ref_is_kept_as_handle(self) -> None:
        # Sample: SecretRef("broker-key") stays. str(handle) is secretref:broker-key.
        tool = RuleRedactor(known=frozenset({"broker-" + "secret"}))
        handle = SecretRef("broker-key")
        result, findings = tool.redact({"broker": handle, "lots": 100})
        assert result["broker"] is handle
        assert str(result["broker"]) == "secretref:broker-key"
        assert findings == []

    def test_secret_ref_name_is_checked(self) -> None:
        # Sample: SecretRef("bad name") raises BAD_ARGUMENT. A 65-character name does too.
        error = code_of(lambda: SecretRef("bad name"))
        assert error is not None
        assert error.code == ErrorCode.BAD_ARGUMENT
        long_name = code_of(lambda: SecretRef("a" * 65))
        assert long_name is not None
        assert long_name.code == ErrorCode.BAD_ARGUMENT


class Modes:
    def test_refuse_mode_stops_on_secret(self) -> None:
        # Sample: Refuse mode on api_key raises SECRET_FINDING. The detail holds no key text.
        tool = RuleRedactor(mode="refuse")
        error = code_of(lambda: tool.redact({"api_key": FAKE_KEY, "lots": 100}))
        assert error is not None
        assert error.code == ErrorCode.SECRET_FINDING
        assert FAKE_KEY not in error.detail
        assert error.detail == "key:api_key"

    def test_redact_mode_returns_findings(self) -> None:
        # Sample: Two copies of api_key give one sorted finding. The finding holds no key text.
        tool = RuleRedactor(mode="redact")
        _result, findings = tool.redact({"api_key": FAKE_KEY, "Password": "sample"})
        assert findings == ["key:api_key", "key:password"]
        assert FAKE_KEY not in " ".join(findings)

    def test_unknown_mode_is_refused(self) -> None:
        # Sample: Mode "warn" raises BAD_ARGUMENT.
        error = code_of(lambda: RuleRedactor(mode="warn"))
        assert error is not None
        assert error.code == ErrorCode.BAD_ARGUMENT


class Shape:
    def test_input_is_not_changed(self) -> None:
        # Sample: The input dict still holds the fake key after redact returns.
        tool = RuleRedactor()
        body = {"api_key": FAKE_KEY, "lots": 100}
        before = copy.deepcopy(body)
        tool.redact(body)
        assert body == before

    def test_shape_is_kept(self) -> None:
        # Sample: A list, a dict, 100, True and None keep their types.
        tool = RuleRedactor()
        result, findings = tool.redact({"lots": [100, True, None], "ok": False})
        assert findings == []
        assert result["lots"] == [100, True, None]
        assert result["ok"] is False
        assert isinstance(result["lots"], list)


class Digest:
    def test_digest_is_equal_for_different_secret_values(self) -> None:
        # Sample: Two api_key values give one redacted body. The two digests are equal.
        tool = RuleRedactor()
        left, _findings = tool.redact(
            {"tool": "broker.book", "api_key": "FAKE-" + ("a" * 12), "lots": 100}
        )
        right, _again = tool.redact(
            {"tool": "broker.book", "api_key": "FAKE-" + ("b" * 12), "lots": 100}
        )
        assert left == right
        assert digest_of(left) == digest_of(right)


class Limits:
    def test_depth_limit_is_64(self) -> None:
        # Sample: 64 nested dicts pass. 65 nested dicts raise BAD_ARGUMENT.

        def nested(levels: int) -> dict[str, Any]:
            value: dict[str, Any] = {"lot": "lot-1"}
            for _index in range(levels - 1):
                value = {"child": value}
            return value

        tool = RuleRedactor()
        assert tool.redact(nested(64))[1] == []
        error = code_of(lambda: tool.redact(nested(65)))
        assert error is not None
        assert error.code == ErrorCode.BAD_ARGUMENT

    def test_pattern_time_is_bounded(self) -> None:
        # Sample: 1000000 characters of near-matches finish in under 2 seconds.
        tool = RuleRedactor()
        piece = "sk-" + ("a" * 19) + " "
        text = piece * (1_000_000 // len(piece))
        started = time.perf_counter()
        result, findings = tool.redact(text)
        elapsed = time.perf_counter() - started
        assert elapsed < 2
        assert findings == []
        assert result == text


class Checks:
    def test_nul_and_surrogate_are_refused(self) -> None:
        # Sample: A NUL in "B-77" raises BAD_ARGUMENT. A lone surrogate does too.
        tool = RuleRedactor()
        nul = code_of(lambda: tool.redact("B-77" + "\x00"))
        assert nul is not None
        assert nul.code == ErrorCode.BAD_ARGUMENT
        surrogate = code_of(lambda: tool.redact("\ud800"))
        assert surrogate is not None
        assert surrogate.code == ErrorCode.BAD_ARGUMENT


class Port:
    def test_redactor_matches_port_signature(self) -> None:
        # Sample: RuleRedactor.redact has the same parameter names as the port.
        port = [name for name in inspect.signature(Redactor.redact).parameters if name != "self"]
        concrete = [
            name for name in inspect.signature(RuleRedactor.redact).parameters if name != "self"
        ]
        assert concrete == port


class Hardening:
    def test_long_letter_text_is_fast(self) -> None:
        # Sample: Redact 1,000,000 letters "a". The time is under 2 s. The text stays.
        start = time.monotonic()
        result, findings = RuleRedactor().redact("a" * 1_000_000)
        assert time.monotonic() - start < 2
        assert result == "a" * 1_000_000
        assert findings == []

    def test_scheme_flood_is_fast(self) -> None:
        # Sample: Redact "a://" then 999,000 letters "b". The time is under 2 s.
        text = "a://" + "b" * 999_000
        start = time.monotonic()
        RuleRedactor().redact(text)
        assert time.monotonic() - start < 2

    def test_private_key_block_is_removed(self) -> None:
        # Sample: A BEGIN line, body MIIEFAKEKEY and an END line give "[REDACTED]" only.
        dashes = "-" * 5
        head = f"{dashes}BEGIN RSA PRIVATE KEY{dashes}"
        tail = f"{dashes}END RSA PRIVATE KEY{dashes}"
        block = f"{head}\nMIIEFAKEKEY\n{tail}"
        result, findings = RuleRedactor().redact(block)
        assert result == "[REDACTED]"
        assert findings == ["pattern:private_key_block"]

    def test_token_key_names_are_redacted(self) -> None:
        # Sample: auth_token, x-api-key and cookie hold fake values. Each becomes [REDACTED].
        value = {"auth_token": "FAKE-1", "x-api-key": "FAKE-2", "cookie": "FAKE-3", "lots": 100}
        result, _ = RuleRedactor().redact(value)
        assert result == {
            "auth_token": "[REDACTED]",
            "x-api-key": "[REDACTED]",
            "cookie": "[REDACTED]",
            "lots": 100,
        }

    def test_keyword_value_with_dash_is_found(self) -> None:
        # Sample: "token: FAKE-tok-12345678901234" and a JSON password give findings.
        tool = RuleRedactor()
        _, first = tool.redact("token: FAKE-tok-12345678901234")
        result, second = tool.redact('{"password": "FAKE-pw-1234567890"}')
        assert first == ["pattern:keyword_secret"]
        assert second == ["pattern:keyword_secret"]
        assert "FAKE-pw" not in result

    def test_provider_key_as_dict_key_is_found(self) -> None:
        # Sample: The dict key is "sk-" plus 24 letters "A". The key becomes [REDACTED].
        key = "sk-" + "A" * 24
        result, findings = RuleRedactor().redact({key: 1})
        assert result == {"[REDACTED]": 1}
        assert findings == ["pattern:provider_key"]

    def test_business_text_stays(self) -> None:
        # Sample: "token count = 123" and "max_tokens" keep their values.
        text = "Secret Santa booking B-77: 100 shares; token count = 1234567890123456789"
        result, findings = RuleRedactor().redact({"max_tokens": 5, "note": text})
        assert result == {"max_tokens": 5, "note": text}
        assert findings == []


class HardeningTwo:
    def test_many_key_headers_are_fast(self) -> None:
        # Sample: 35,000 BEGIN PRIVATE KEY lines with no END line redact in under 2 s.
        dashes = "-" * 5
        text = (f"{dashes}BEGIN PRIVATE KEY{dashes}\n") * 35_000
        start = time.monotonic()
        result, findings = RuleRedactor().redact(text)
        assert time.monotonic() - start < 2
        assert result == "[REDACTED]"
        assert findings == ["pattern:private_key_block"]

    def test_key_block_without_end_line_loses_its_body(self) -> None:
        # Sample: A BEGIN line and body MIIEFAKEKEY with no END line. The body is gone.
        dashes = "-" * 5
        result, _ = RuleRedactor().redact(f"note {dashes}BEGIN PRIVATE KEY{dashes}\nMIIEFAKEKEY")
        assert result == "note [REDACTED]"

    def test_provider_key_in_key_name_is_not_in_finding(self) -> None:
        # Sample: Key "token_" plus an sk- value. Output key and finding hold no sk- text.
        key = "token_sk-" + "A" * 24
        tool = RuleRedactor()
        result, findings = tool.redact({key: "FAKE-1"})
        assert "sk-AAAA" not in str(result)
        assert "sk-AAAA" not in str(findings)

    def test_business_token_counts_keep_their_type(self) -> None:
        # Sample: reasoning_tokens 7, tokenizer "bpe" and secretary "A. Rossi" stay as they are.
        value = {"reasoning_tokens": 7, "cache_read_input_tokens": 9, "tokenizer": "bpe"}
        value["secretary"] = "A. Rossi"
        result, findings = RuleRedactor().redact(value)
        assert result == value
        assert findings == []

    def test_camel_and_upper_env_names_are_found(self) -> None:
        # Sample: Key apiKey, text DB_PASSWORD=Hunter2xyz and AUTH_TOKEN=FAKE-tok-123456.
        tool = RuleRedactor()
        result, _ = tool.redact({"apiKey": "FAKE-1"})
        assert result == {"apiKey": "[REDACTED]"}
        text, findings = tool.redact("DB_PASSWORD=Hunter2xyz AUTH_TOKEN=FAKE-tok-123456")
        assert "Hunter2xyz" not in text
        assert "FAKE-tok" not in text
        assert findings == ["pattern:keyword_secret"]

    def test_two_secret_keys_keep_two_entries(self) -> None:
        # Sample: Two keys of "sk-" plus 24 letters, one with A and one with B. Two entries stay.
        value = {"sk-" + "A" * 24: 1, "sk-" + "B" * 24: 2}
        result, _ = RuleRedactor().redact(value)
        assert len(result) == 2


class HardeningThree:
    def test_provider_usage_keys_keep_their_numbers(self) -> None:
        # Sample: promptTokenCount 12, input_token_count 7 and token_usage 3 keep their ints.
        value = {"promptTokenCount": 12, "totalTokenCount": 20, "input_token_count": 7}
        value["token_usage"] = 3
        result, findings = RuleRedactor().redact(value)
        assert result == value
        assert findings == []

    def test_prefixed_and_camel_text_names_are_found(self) -> None:
        # Sample: SECRET_KEY=..., PASSWORD_HASH=... and "clientSecret": "..." lose the value.
        names = ["SECRET_KEY=", "PASSWORD_HASH=", '{"clientSecret": "']
        text = " ".join(
            name + tag
            for name, tag in zip(
                names, ["FAKEsk123456", "FAKEph123456", "FAKEcs123456"], strict=True
            )
        )
        result, findings = RuleRedactor().redact(text)
        assert "FAKEsk" not in result
        assert "FAKEph" not in result
        assert "FAKEcs" not in result
        assert findings == ["pattern:keyword_secret"]

    def test_token_count_text_stays(self) -> None:
        # Sample: "token_count=1234567890" and "max_tokens=1234567890" stay as they are.
        text = "token_count=1234567890 max_tokens=1234567890 input_token_count=1234567890"
        result, findings = RuleRedactor().redact(text)
        assert result == text
        assert findings == []

    def test_underscore_flood_is_fast(self) -> None:
        # Sample: 500,000 repeats of "a_" redact in under 2 s.
        start = time.monotonic()
        RuleRedactor().redact("a_" * 500_000)
        assert time.monotonic() - start < 2

    def test_collision_with_unchanged_key_keeps_both_values(self) -> None:
        # Sample: A provider key and a key "[REDACTED]" both stay as two entries.
        value = {"sk-" + "A" * 24: 1, "[REDACTED]": 2}
        result, _ = RuleRedactor().redact(value)
        assert sorted(result.values()) == [1, 2]

    def test_other_end_type_keeps_business_text(self) -> None:
        # Sample: A key block ends at its own END line. Text after it stays.
        dashes = "-" * 5
        head = f"{dashes}BEGIN PRIVATE KEY{dashes}"
        tail = f"{dashes}END PRIVATE KEY{dashes}"
        result, _ = RuleRedactor().redact(f"{head}\nMIIEFAKEKEY\n{tail} booking B-77 lots 100")
        assert result == "[REDACTED] booking B-77 lots 100"


class HardeningFour:
    def test_many_colliding_keys_are_fast(self) -> None:
        # Sample: 20,000 keys of "sk-" plus 24 letters each redact in under 2 s. No value is lost.
        value = {f"sk-{number:024d}": number for number in range(20000)}
        start = time.monotonic()
        result, _ = RuleRedactor().redact(value)
        assert time.monotonic() - start < 2
        assert sorted(result.values()) == list(range(20000))

    def test_basic_token_and_cookie_headers_are_redacted(self) -> None:
        # Sample: Authorization Basic, Authorization Token and Cookie values change.
        text = "Authorization: Basic dXNlcjpwYXNz\nAuthorization: Token abc123def456\n"
        text += "Cookie: sid=FAKE123456"
        result, findings = RuleRedactor().redact(text)
        assert "dXNlcjpwYXNz" not in result
        assert "abc123def456" not in result
        assert "FAKE123456" not in result
        assert findings == ["pattern:auth_header"]

    def test_headers_in_business_text_stay(self) -> None:
        # Sample: "Authorization of booking B-77" and "cookie policy" stay as they are.
        text = "Authorization of booking B-77 for 100 shares; cookie policy applies"
        result, findings = RuleRedactor().redact(text)
        assert result == text
        assert findings == []


class HardeningFive:
    def test_quoted_header_forms_are_redacted(self) -> None:
        # Sample: JSON, Python repr and "Authorization=Basic" forms lose the value.
        forms = [
            '{"Authorization": "Basic RkFLRXVzZXI6RkFLRXB3"}',
            "{'Authorization': 'Basic RkFLRXVzZXI6RkFLRXB3'}",
            '{"Cookie": "sid=FAKEck123456"}',
            "Authorization=Basic RkFLRXVzZXI6RkFLRXB3",
            '"Authorization":"Token FAKEtk123456"',
        ]
        for text in forms:
            result, findings = RuleRedactor().redact(text)
            assert "RkFLRXVz" not in result
            assert "FAKEck" not in result
            assert "FAKEtk" not in result
            assert findings == ["pattern:auth_header"]

    def test_digest_header_is_redacted_to_line_end(self) -> None:
        # Sample: A Digest header with a response value loses the whole line after the scheme.
        text = (
            'Authorization: Digest username="FAKEuser", response="FAKEresp0123456789ab"\nlots 100'
        )
        result, _ = RuleRedactor().redact(text)
        assert "FAKEresp" not in result
        assert "FAKEuser" not in result
        assert result.endswith("\nlots 100")


def test_keyword_form_redacts_a_value_of_six_characters_or_more() -> None:
    # Sample: "password=hunt3r!" has 7 characters and is redacted. "token count = 12" stays.
    tool = RuleRedactor()
    kept, none = tool.redact("token count = 12")
    assert (kept, none) == ("token count = 12", [])
    cleaned, found = tool.redact("login password=hunt3r! now")
    assert "hunt3r" not in cleaned
    assert found == ["pattern:keyword_secret"]


def test_fingerprint_differs_for_other_known_values_of_equal_count() -> None:
    # Sample: Known value A and known value B give 2 digests. The digest text holds no value.
    a = RuleRedactor(known=frozenset({"acct-pin-778899"})).fingerprint()
    b = RuleRedactor(known=frozenset({"acct-pin-000111"})).fingerprint()
    again = RuleRedactor(known=frozenset({"acct-pin-778899"})).fingerprint()
    assert a != b
    assert a == again
    assert "778899" not in a
