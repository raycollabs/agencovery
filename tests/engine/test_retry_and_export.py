from pathlib import Path

import pytest
from engine_support import TENANT
from test_checkpoint import build

from agencovery.engine.effects import EffectResult
from agencovery.engine.retry import DEFAULT_TAXONOMY, decide_retry, load_taxonomy
from agencovery.export import trajectory_spans
from agencovery.model import EffectClass
from agencovery.redact import RuleRedactor


def one_call(work: Path, request: dict[str, object]) -> tuple[list, object]:
    # Sample: Run one model call with the given request. Get the events and the store.
    env, runner, _, _ = build(work)
    runner.run_effect(
        step="m-1",
        safety_class=EffectClass.MODEL_CALL,
        request=request,
        call=lambda k: EffectResult({"text": "Book lot-1"}, usage={"input_tokens": 12}),
    )
    return env.store.read_events(env.run_id, tenant=TENANT), env.store


class TestRetry:
    def test_retry_follows_the_taxonomy_data(self) -> None:
        # Sample: rate_limited attempt 2 retries after 4 s. Attempt 5 stops. invalid_request stops.
        assert decide_retry(DEFAULT_TAXONOMY, "rate_limited", 2).delay_seconds == 4
        assert not decide_retry(DEFAULT_TAXONOMY, "rate_limited", 5).retry
        assert decide_retry(DEFAULT_TAXONOMY, "invalid_request", 1).reason == "not_retryable"
        assert decide_retry(DEFAULT_TAXONOMY, "weird", 1).reason == "unknown_class"

    def test_taxonomy_loads_from_text_and_refuses_a_bad_row(self) -> None:
        # Sample: A row with an extra key raises ValueError. A good row loads.
        good = '{"timeout": {"retry": true, "max_attempts": 2, "base_delay_seconds": 1}}'
        assert load_taxonomy(good)["timeout"]["max_attempts"] == 2
        with pytest.raises(ValueError):
            load_taxonomy('{"timeout": {"retry": true, "extra": 1}}')


class TestTrajectory:
    def test_span_has_metadata_and_no_text_by_default(self, work: Path) -> None:
        # Sample: One model call gives one span with operation chat, 12 input tokens and no text.
        events, _ = one_call(work, {"prompt": "Book 100 shares"})
        spans = trajectory_spans(events)
        assert len(spans) == 1
        attrs = spans[0]["attributes"]
        assert attrs["gen_ai.operation.name"] == "chat"
        assert attrs["gen_ai.usage.input_tokens"] == 12
        assert "agencovery.request_text" not in attrs

    def test_text_export_is_redacted_and_needs_a_redactor(self, work: Path) -> None:
        # Sample: The request holds api_key. The exported text has no secret. A reader alone raises.
        value = "-".join(["sample", "secret", "value", "1234"])
        events, store = one_call(work, {"prompt": "Book", "api_key": value})

        def reader(digest: str) -> bytes:
            return store.get_payload(digest, tenant=TENANT)  # type: ignore[attr-defined]

        with pytest.raises(ValueError):
            trajectory_spans(events, read_payload=reader)
        spans = trajectory_spans(events, read_payload=reader, redactor=RuleRedactor())
        text = spans[0]["attributes"].get("agencovery.request_text", "")
        assert value not in text
