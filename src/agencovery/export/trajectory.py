import json
from collections.abc import Callable
from typing import Any

from agencovery.model import EffectClass, Event, EventKind
from agencovery.ports import Redactor

OPERATION = {
    EffectClass.MODEL_CALL.value: "chat",
    EffectClass.PURE_READ.value: "retrieval",
}


def trajectory_spans(
    events: list[Event],
    *,
    read_payload: Callable[[str], bytes] | None = None,
    redactor: Redactor | None = None,
) -> list[dict[str, Any]]:
    # Sample: A run with 1 model call gives 1 span with operation "chat". No text inside.
    # Sample: Give a reader and a redactor. The span holds the redacted request and answer text.
    if read_payload is not None and redactor is None:
        raise ValueError("a payload reader needs a redactor")
    receipts = {
        (e.effect_key, e.attempt): e for e in events if e.kind == EventKind.EFFECT_RECEIPT.value
    }
    spans: list[dict[str, Any]] = []
    for intent in events:
        if intent.kind != EventKind.EFFECT_INTENT.value:
            continue
        receipt = receipts.get((intent.effect_key, intent.attempt))
        safety = str(intent.body["safety_class"])
        attributes: dict[str, Any] = {
            "gen_ai.operation.name": OPERATION.get(safety, "execute_tool"),
            "agencovery.run_id": intent.run_id,
            "agencovery.effect_key": intent.effect_key,
            "agencovery.attempt": intent.attempt,
            "agencovery.safety_class": safety,
            "agencovery.request_digest": intent.body["request_digest"],
        }
        if receipt is not None:
            attributes["agencovery.outcome"] = receipt.body["outcome"]
            attributes["agencovery.result_digest"] = receipt.body["result_digest"]
            usage = receipt.body.get("usage") or {}
            if "input_tokens" in usage:
                attributes["gen_ai.usage.input_tokens"] = usage["input_tokens"]
            if "output_tokens" in usage:
                attributes["gen_ai.usage.output_tokens"] = usage["output_tokens"]
        if read_payload is not None and redactor is not None:
            _add_text(attributes, intent, receipt, read_payload, redactor)
        spans.append(
            {
                "name": f"{attributes['gen_ai.operation.name']} {intent.effect_key}",
                "start": intent.at,
                "end": receipt.at if receipt is not None else None,
                "attributes": attributes,
            }
        )
    return spans


def _add_text(
    attributes: dict[str, Any],
    intent: Event,
    receipt: Event | None,
    read_payload: Callable[[str], bytes],
    redactor: Redactor,
) -> None:
    # Sample: The request payload holds an api_key. The span text shows the redaction marker.
    request_payload = intent.body.get("request_payload_digest")
    if request_payload:
        value, _ = redactor.redact(json.loads(read_payload(str(request_payload))))
        attributes["agencovery.request_text"] = json.dumps(value, sort_keys=True)
    result_payload = receipt.body.get("result_payload_digest") if receipt is not None else None
    if result_payload:
        value, _ = redactor.redact(json.loads(read_payload(str(result_payload))))
        attributes["agencovery.result_text"] = json.dumps(value, sort_keys=True)
