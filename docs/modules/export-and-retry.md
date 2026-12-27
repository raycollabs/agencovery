# Trajectory export and retry taxonomy (phase 3, P3-5 and P3-6)

Status: phase 3 work in progress.

## Trajectory export

`trajectory_spans(events, read_payload=None, redactor=None)` turns the effects of a run into spans. Each span follows the OpenTelemetry GenAI attribute names where one exists (`gen_ai.operation.name`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`) and adds `agencovery.*` attributes for the run id, effect key, safety class, outcome and digests.

1. The default export holds metadata and digests only. No request or answer text leaves the log.
2. Text export is opt-in. It needs a payload reader and a redactor. A reader with no redactor raises ValueError.
3. The function returns plain dictionaries. It has no OpenTelemetry dependency. `send_spans` sends them.

## Send a run to OpenTelemetry

`send_spans(events, exporter, service_name="agencovery")` builds real spans and gives them to an OpenTelemetry span exporter. It needs the extra `otel`.

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

events = store.read_events(run_id, tenant="T-ACME")
send_spans(events, OTLPSpanExporter(endpoint="http://127.0.0.1:4318/v1/traces"))
```

The package `opentelemetry-exporter-otlp-proto-http` has that exporter. Install it separately.

1. One run is one trace. The first span is `invoke_agent` with the run ID. Each effect attempt is a child span.
2. An effect with no receipt has the status ERROR and the text "no receipt". It ends at the time of the last event.
3. The IDs come from the run ID, the effect key and the attempt. A second send has the same IDs. A collector can store them two times, so send each run one time, after its end.
4. Text stays in the log unless you give a payload reader and a redactor.
5. A collector failure raises STORE_UNAVAILABLE. The run log does not change.
6. `send_spans` waits for the exporter. Do not call it in an event loop or between two effects.

## Retry taxonomy

The failure taxonomy is data: a map from an error class to `retry`, `max_attempts` and `base_delay_seconds`. `decide_retry(taxonomy, error_class, attempt)` returns retry or stop with a reason (`retry`, `not_retryable`, `attempts_used`, `unknown_class`). The delay doubles for each attempt. `load_taxonomy(text)` reads the data from JSON and refuses a row with other keys.

The engine does not call `decide_retry` by itself yet. The adapter that owns the call loop uses it.

## Tests for the OpenTelemetry sender

| Class | Function | Goal |
|---|---|---|
| TestSendSpans | `test_run_is_one_trace_with_a_root` | Run is one trace with a root. |
| TestSendSpans | `test_open_effect_has_an_error_status` | Open effect has an error status. |
| TestSendSpans | `test_repeat_has_the_same_ids` | Repeat has the same ids. |
| TestSendSpans | `test_collector_failure_raises` | Collector failure raises. |
| TestSendSpans | `test_no_text_leaves_by_default` | No text leaves by default. |

1. `test_run_is_one_trace_with_a_root`. Send 2 effects. The collector gets 3 spans of 1 trace. The root is the parent.
2. `test_open_effect_has_an_error_status`. The booking has no receipt. The span says ERROR and "no receipt".
3. `test_repeat_has_the_same_ids`. Send the run two times. Each span has the same ID in both sends.
4. `test_collector_failure_raises`. The collector is down. Raise STORE_UNAVAILABLE.
5. `test_no_text_leaves_by_default`. The model says "Book lot-1". No span holds this text.
