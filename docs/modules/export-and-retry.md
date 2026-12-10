# Trajectory export and retry taxonomy (phase 3, P3-5 and P3-6)

Status: phase 3 work in progress.

## Trajectory export

`trajectory_spans(events, read_payload=None, redactor=None)` turns the effects of a run into spans. Each span follows the OpenTelemetry GenAI attribute names where one exists (`gen_ai.operation.name`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`) and adds `agencovery.*` attributes for the run id, effect key, safety class, outcome and digests.

1. The default export holds metadata and digests only. No request or answer text leaves the log.
2. Text export is opt-in. It needs a payload reader and a redactor. A reader with no redactor raises ValueError.
3. The function returns plain dictionaries. It has no OpenTelemetry dependency. The caller sends the dictionaries to an exporter of its choice.

## Retry taxonomy

The failure taxonomy is data: a map from an error class to `retry`, `max_attempts` and `base_delay_seconds`. `decide_retry(taxonomy, error_class, attempt)` returns retry or stop with a reason (`retry`, `not_retryable`, `attempts_used`, `unknown_class`). The delay doubles for each attempt. `load_taxonomy(text)` reads the data from JSON and refuses a row with other keys.

The engine does not call `decide_retry` by itself yet. The adapter that owns the call loop uses it.
