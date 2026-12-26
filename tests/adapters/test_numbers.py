from typing import Any

import pytest

from agencovery.adapters import Session, open_session
from agencovery.adapters.numbers import decode_floats, encode_floats
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, RunState, digest_of
from agencovery.redact.rules import RuleRedactor
from agencovery.store.memory import MemoryStore


def session_of(store: MemoryStore, worker: str) -> Session:
    # Sample: Claim R-ORDER-1 as W1 with a lease of 1 s. Get a session.
    found = open_session(
        store, tenant="T-ACME", worker=worker, code_revisions=["rev-a1"], lease_seconds=30
    )
    assert found is not None
    return found


def store_with_run() -> MemoryStore:
    # Sample: Make one run for order #W2378156. Get the store.
    store = MemoryStore()
    store.create_run(
        tenant="T-ACME",
        request_key="W2378156",
        spec_digest=digest_of("S-ORDER"),
        pins={},
        code_revision="rev-a1",
        max_micro_usd=1000,
        requester="U-ANA",
        principal="agent-order",
    )
    return store


class TestNumbers:
    def test_round_trip_keeps_each_number(self) -> None:
        # Sample: Encode 23.45, 1.0, -0.0 and 1e-07. Decode. Get the same types and text.
        value = {"prices": [23.45, 1.0, -0.0, 1e-07], "qty": 100, "ok": True, "none": None}
        assert repr(decode_floats(encode_floats(value))) == repr(value)

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), {"$float": "1.5"}])
    def test_unsafe_values_are_refused(self, bad: Any) -> None:
        # Sample: Encode NaN. Get BAD_ARGUMENT. Encode a dict with "$float". Get it too.
        with pytest.raises(AgencoveryError) as caught:
            encode_floats({"x": bad})
        assert caught.value.code == ErrorCode.BAD_ARGUMENT

    def test_unsafe_call_with_a_price_is_recorded_once(self) -> None:
        # Sample: Refund 54.04. The result holds 54.04. A repeat returns it and sends no call.
        store = store_with_run()
        session = session_of(store, "W1")
        sent: list[float] = []

        @session.effect(EffectClass.EXTERNAL_UNSAFE, step="refund")
        def refund(amount: float) -> dict[str, Any]:
            sent.append(amount)
            return {"order": "#W2378156", "amount": amount}

        expected = {"order": "#W2378156", "amount": 54.04}
        assert refund(54.04) == refund(54.04) == expected
        assert sent == [54.04]
        session.end(RunState.SUCCEEDED)
        store.verify_chain(session.run_id, tenant="T-ACME")

    def test_checkpoint_state_keeps_a_price(self) -> None:
        # Sample: Checkpoint a total of 99.9. Release the run. W2 restores a total of 99.9.
        from datetime import UTC, datetime, timedelta

        now = [datetime(2026, 12, 26, 10, 0, tzinfo=UTC)]
        store = store_with_run()
        store._clock = lambda: now[0]
        session_of(store, "W1").checkpoint({"total": 99.9})
        now[0] += timedelta(seconds=31)
        assert session_of(store, "W2").restored_state() == {"total": 99.9}

    def test_redacted_digits_come_back_as_text(self) -> None:
        # Sample: The known value is 778899. A tool returns 778899.5. Get "[REDACTED].5" two times.
        session = session_of(store_with_run(), "W1")
        session.redactor = RuleRedactor(known=frozenset({"778899"}))
        read = session.effect(EffectClass.PURE_READ, step="balance")(lambda: {"v": 778899.5})
        assert read() == read() == {"v": "[REDACTED].5"}
