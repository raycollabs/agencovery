from collections.abc import Callable
from pathlib import Path

import pytest
from engine_support import TENANT
from test_checkpoint import build

from agencovery.engine.effects import EffectResult
from agencovery.engine.replay import ReplayEnvironment
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, canonical_json

MODEL_1 = {"model": "scripted-1", "prompt": "Book 100 shares of B-77"}
MODEL_2 = {"model": "scripted-1", "prompt": "Confirm lot-1"}
BOOK = {"broker": "lot-1", "shares": 100}


def recorded_run(work: Path) -> tuple[list, Callable[[str], bytes]]:
    # Sample: Run 2 model calls and 1 booking with stored results. Get the events and a reader.
    env, runner, _, _ = build(work)
    steps = [
        ("m-1", EffectClass.MODEL_CALL, MODEL_1, {"text": "Book lot-1"}),
        ("lot-1", EffectClass.EXTERNAL_IDEMPOTENT, BOOK, {"booked": 1}),
        ("m-2", EffectClass.MODEL_CALL, MODEL_2, {"text": "Done"}),
    ]
    for step, cls, request, result in steps:
        runner.run_effect(
            step=step, safety_class=cls, request=request, call=lambda k, r=result: EffectResult(r)
        )
    events = env.store.read_events(env.run_id, tenant=TENANT)
    return events, lambda digest: env.store.get_payload(digest, tenant=TENANT)


class TestReplay:
    def test_offline_replay_uses_recorded_environment_only(self, work: Path) -> None:
        # Sample: Replay 3 calls with no network. The answers match. The count is 3.
        events, reader = recorded_run(work)
        replay = ReplayEnvironment(events, reader)
        assert replay.call(MODEL_1) == {"text": "Book lot-1"}
        assert replay.call(BOOK) == {"booked": 1}
        assert replay.call(MODEL_2) == {"text": "Done"}
        assert replay.finish() == 3

    def test_replay_detects_a_changed_recorded_answer(self, work: Path) -> None:
        # Sample: The stored answer of call 2 changes. Replay stops at call 2 with REPLAY_DIVERGED.
        events, reader = recorded_run(work)
        changed = canonical_json({"booked": 2})
        replay = ReplayEnvironment(
            events, lambda d: changed if d == reader_digest(events) else reader(d)
        )
        replay.call(MODEL_1)
        with pytest.raises(AgencoveryError) as caught:
            replay.call(BOOK)
        assert caught.value.code == ErrorCode.REPLAY_DIVERGED
        assert "answer 2" in caught.value.detail

    def test_replay_refuses_a_new_request_and_a_missing_call(self, work: Path) -> None:
        # Sample: A call with a new prompt raises REPLAY_DIVERGED. Stopping early raises it too.
        events, reader = recorded_run(work)
        with pytest.raises(AgencoveryError) as extra:
            ReplayEnvironment(events, reader).call({"model": "scripted-1", "prompt": "Sell all"})
        assert extra.value.code == ErrorCode.REPLAY_DIVERGED
        short = ReplayEnvironment(events, reader)
        short.call(MODEL_1)
        with pytest.raises(AgencoveryError) as missing:
            short.finish()
        assert missing.value.code == ErrorCode.REPLAY_DIVERGED


def reader_digest(events: list) -> str:
    # Sample: Return the result payload digest of the 2nd recorded effect (the booking).
    receipts = [e for e in events if e.kind == "EFFECT_RECEIPT"]
    return str(receipts[1].body["result_payload_digest"])
