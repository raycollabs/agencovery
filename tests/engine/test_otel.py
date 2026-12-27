from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from agencovery.adapters import open_session
from agencovery.export import send_spans
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, Event, digest_of
from agencovery.store.memory import MemoryStore

pytest.importorskip("opentelemetry.sdk", reason="opentelemetry-sdk is not installed (extra otel)")


class Collector:
    def __init__(self, works: bool = True) -> None:
        # Sample: A collector that is down returns FAILURE.
        self.spans: list[Any] = []
        self.works = works

    def export(self, spans: Sequence[Any]) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        self.spans += spans
        return SpanExportResult.SUCCESS if self.works else SpanExportResult.FAILURE


def trade_events() -> list[Event]:
    # Sample: One model call has a receipt. The booking of lot-1 times out with no receipt.
    store = MemoryStore()
    store.create_run(
        tenant="T-ACME",
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={},
        code_revision="rev-a1",
        max_micro_usd=1000,
        requester="U-ANA",
        principal="agent-trade",
    )
    session = open_session(store, tenant="T-ACME", worker="W1", code_revisions=["rev-a1"])
    assert session is not None
    session.effect(EffectClass.MODEL_CALL, step="m-1")(lambda: {"text": "Book lot-1"})()

    def book() -> dict[str, Any]:
        raise TimeoutError("broker")

    with pytest.raises(TimeoutError):
        session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-1")(book)()
    return store.read_events(session.run_id, tenant="T-ACME")


class TestSendSpans:
    def test_run_is_one_trace_with_a_root(self) -> None:
        # Sample: Send 2 effects. The collector gets 3 spans of 1 trace. The root is the parent.
        out = Collector()
        assert send_spans(trade_events(), out) == 3
        root, model, booking = out.spans
        assert root.parent is None and root.name.startswith("invoke_agent R-")
        assert {s.context.trace_id for s in out.spans} == {root.context.trace_id}
        assert model.parent == booking.parent == root.context
        assert all(s.start_time <= s.end_time for s in out.spans)
        assert model.attributes["gen_ai.operation.name"] == "chat"

    def test_open_effect_has_an_error_status(self) -> None:
        # Sample: The booking has no receipt. The span says ERROR and "no receipt".
        out = Collector()
        send_spans(trade_events(), out)
        assert out.spans[1].status.is_unset
        assert not out.spans[2].status.is_ok
        assert out.spans[2].status.description == "no receipt"

    def test_repeat_has_the_same_ids(self) -> None:
        # Sample: Send the run two times. Each span has the same ID in both sends.
        events, one, two = trade_events(), Collector(), Collector()
        send_spans(events, one)
        send_spans(events, two)
        assert [s.context for s in one.spans] == [s.context for s in two.spans]
        assert len({s.context.span_id for s in one.spans}) == 3

    def test_collector_failure_raises(self) -> None:
        # Sample: The collector is down. Raise STORE_UNAVAILABLE.
        with pytest.raises(AgencoveryError) as caught:
            send_spans(trade_events(), Collector(works=False))
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE

    def test_no_text_leaves_by_default(self, tmp_path: Path) -> None:
        # Sample: The model says "Book lot-1". No span holds this text.
        out = Collector()
        send_spans(trade_events(), out)
        assert "Book lot-1" not in str([dict(s.attributes) for s in out.spans])
