import hashlib
from collections.abc import Callable
from datetime import datetime
from typing import Any

from agencovery.export.trajectory import trajectory_spans
from agencovery.model import AgencoveryError, ErrorCode, Event, Outcome
from agencovery.ports import Redactor


def _id(size: int, *parts: object) -> int:
    # Sample: Give 8 bytes and R-1, key K1, attempt 1. Get the same number on each call.
    text = "\n".join(str(part) for part in parts).encode("utf-8")
    return int.from_bytes(hashlib.sha256(text).digest()[:size], "big") or 1


def _nanos(text: str) -> int:
    # Sample: "2026-12-27T10:00:00.250000Z" gives a number that ends with 250000000.
    delta = datetime.fromisoformat(text) - datetime.fromisoformat("1970-01-01T00:00:00+00:00")
    return ((delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1000


def send_spans(
    events: list[Event],
    exporter: Any,
    *,
    service_name: str = "agencovery",
    read_payload: Callable[[str], bytes] | None = None,
    redactor: Redactor | None = None,
) -> int:
    # Sample: Send run R-1 with 1 model call and 2 bookings. The exporter gets 4 spans, 1 trace.
    # Sample: The booking of lot-2 has no receipt. Its span has status ERROR, "no receipt".
    # Sample: The collector is down. Raise STORE_UNAVAILABLE. The run log does not change.
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.trace.export import SpanExportResult
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope
    from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

    if not events:
        return 0
    run_id = events[0].run_id
    if any(event.run_id != run_id for event in events):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "events of one run needed")
    resource = Resource.create({"service.name": service_name})
    scope = InstrumentationScope("agencovery")
    trace_id = _id(16, run_id)
    last = events[-1].at

    def context(*parts: object) -> Any:
        flags = TraceFlags(TraceFlags.SAMPLED)
        return SpanContext(trace_id, _id(8, run_id, *parts), is_remote=False, trace_flags=flags)

    root = context("run")
    spans = [
        ReadableSpan(
            name=f"invoke_agent {run_id}",
            context=root,
            resource=resource,
            attributes={"gen_ai.operation.name": "invoke_agent", "agencovery.run_id": run_id},
            kind=SpanKind.INTERNAL,
            start_time=_nanos(events[0].at),
            end_time=_nanos(last),
            instrumentation_scope=scope,
        )
    ]
    for item in trajectory_spans(events, read_payload=read_payload, redactor=redactor):
        found = item["attributes"]
        outcome = found.get("agencovery.outcome")
        status = Status(StatusCode.UNSET)
        if outcome is None:
            status = Status(StatusCode.ERROR, "no receipt")
        elif outcome != Outcome.OK.value:
            status = Status(StatusCode.ERROR, str(outcome))
        key, attempt = found["agencovery.effect_key"], found["agencovery.attempt"]
        spans.append(
            ReadableSpan(
                name=item["name"],
                context=context(key, attempt),
                parent=root,
                resource=resource,
                attributes={k: v for k, v in found.items() if v is not None},
                kind=SpanKind.INTERNAL,
                status=status,
                start_time=_nanos(item["start"]),
                end_time=_nanos(item["end"] or last),
                instrumentation_scope=scope,
            )
        )
    if exporter.export(spans) != SpanExportResult.SUCCESS:
        raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "span exporter")
    return len(spans)
