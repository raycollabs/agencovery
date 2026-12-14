import pytest

from agencovery.model.digest import MAX_DEPTH, canonical_json, event_digest
from agencovery.model.errors import AgencoveryError, ErrorCode
from agencovery.model.states import RunState, check_transition


def _code(call) -> ErrorCode:  # type: ignore[no-untyped-def]
    with pytest.raises(AgencoveryError) as caught:
        call()
    return caught.value.code


def test_lone_surrogate_in_text_is_refused() -> None:
    # Sample: Hash the text "bad" with a lone surrogate. Get BAD_ARGUMENT.
    assert _code(lambda: canonical_json({"note": "bad\ud800"})) == ErrorCode.BAD_ARGUMENT


def test_nul_character_in_text_is_refused() -> None:
    # Sample: Hash the text "a" and U+0000 and "b". Get BAD_ARGUMENT.
    assert _code(lambda: canonical_json({"note": "a\x00b"})) == ErrorCode.BAD_ARGUMENT


def test_key_that_is_not_text_is_refused() -> None:
    # Sample: Hash a dict with the key 7. Get BAD_ARGUMENT.
    assert _code(lambda: canonical_json({7: "x"})) == ErrorCode.BAD_ARGUMENT


def test_nesting_deeper_than_the_limit_is_refused() -> None:
    # Sample: Nest lists to MAX_DEPTH plus 1 levels. Get BAD_ARGUMENT.
    value: list[object] = []
    for _ in range(MAX_DEPTH + 1):
        value = [value]
    assert _code(lambda: canonical_json(value)) == ErrorCode.BAD_ARGUMENT


def test_integer_above_64_bits_is_refused() -> None:
    # Sample: Hash the integer 2 to the power 63. It is one above the maximum. Get BAD_ARGUMENT.
    assert _code(lambda: canonical_json({"n": 2**63})) == ErrorCode.BAD_ARGUMENT


def test_event_body_that_is_not_a_dict_is_refused() -> None:
    # Sample: Digest event 1 of R-TRADE-0042 with the body as a list. Get BAD_ARGUMENT.
    def call() -> str:
        return event_digest(
            run_id="R-TRADE-0042",
            seq=1,
            generation=1,
            kind="RUN_CREATED",
            at="2026-12-12T10:00:00Z",
            effect_key=None,
            attempt=None,
            body=[],  # type: ignore[arg-type]
            payload_digest=None,
            prev_digest="0" * 64,
        )

    assert _code(call) == ErrorCode.BAD_ARGUMENT


def test_leaving_an_ended_state_is_refused() -> None:
    # Sample: Move SUCCEEDED to RUNNING. Get ILLEGAL_TRANSITION.
    assert (
        _code(lambda: check_transition(RunState.SUCCEEDED, RunState.RUNNING))
        == ErrorCode.ILLEGAL_TRANSITION
    )
