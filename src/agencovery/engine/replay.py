import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode, Event, EventKind, digest_of


@dataclass(frozen=True)
class Recorded:
    effect_key: str
    request_digest: str
    result_digest: str
    result_payload_digest: str


class ReplayEnvironment:
    def __init__(self, events: list[Event], read_payload: Callable[[str], bytes]) -> None:
        # Sample: A log with 2 model calls and 1 booking gives 3 recorded effects in intent order.
        self.read_payload = read_payload
        self.position = 0
        receipts = {
            (e.effect_key, e.attempt): e.body
            for e in events
            if e.kind == EventKind.EFFECT_RECEIPT.value
        }
        self.recorded: list[Recorded] = []
        for e in events:
            if e.kind != EventKind.EFFECT_INTENT.value:
                continue
            receipt = receipts.get((e.effect_key, e.attempt))
            if receipt is None or e.effect_key is None:
                continue
            payload = receipt.get("result_payload_digest")
            if payload is None:
                raise AgencoveryError(ErrorCode.PAYLOAD_PURGED, e.effect_key)
            self.recorded.append(
                Recorded(
                    e.effect_key,
                    str(e.body["request_digest"]),
                    str(receipt["result_digest"]),
                    str(payload),
                )
            )

    def call(self, request: dict[str, Any]) -> dict[str, Any]:
        # Sample: The 2nd call has the request of recorded effect 2. Get its answer. No network.
        if self.position >= len(self.recorded):
            raise AgencoveryError(ErrorCode.REPLAY_DIVERGED, f"extra call {self.position + 1}")
        item = self.recorded[self.position]
        self.position += 1
        if digest_of(request) != item.request_digest:
            raise AgencoveryError(ErrorCode.REPLAY_DIVERGED, f"call {self.position}")
        result: dict[str, Any] = json.loads(self.read_payload(item.result_payload_digest))
        if digest_of(result) != item.result_digest:
            raise AgencoveryError(ErrorCode.REPLAY_DIVERGED, f"answer {self.position}")
        return result

    def finish(self) -> int:
        # Sample: 3 recorded effects and 3 calls give 3. Only 2 calls raise REPLAY_DIVERGED.
        if self.position != len(self.recorded):
            raise AgencoveryError(ErrorCode.REPLAY_DIVERGED, f"missing call {self.position + 1}")
        return self.position
