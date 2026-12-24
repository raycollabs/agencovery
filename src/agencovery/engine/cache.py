import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.model import (
    AgencoveryError,
    CacheEntry,
    EffectClass,
    ErrorCode,
    EventKind,
    canonical_json,
)


@dataclass(frozen=True)
class CachedCall:
    result: dict[str, Any]
    hit: bool
    key_digest: str


class ModelCache:
    def __init__(self, runner: EffectRunner, *, namespace: str) -> None:
        # Sample: Make a cache for R-TRADE-0042 in namespace "replay". Use it only by opt-in.
        self.runner = runner
        self.namespace = namespace

    def call(
        self,
        *,
        step: str,
        request: dict[str, Any],
        call: Callable[[str], EffectResult],
        reserve_micro_usd: int = 0,
    ) -> CachedCall:
        # Sample: Ask prompt P-1 twice. The first call runs the model. The second call does not.
        # Sample: The store returns bytes that differ from P-1. Raise CACHE_KEY_COLLISION. No call.
        lease, store = self.runner.lease, self.runner.store
        lease.check()
        safe = self.runner.payload_policy.minimize_request(
            request, operation_kind=EffectClass.MODEL_CALL.value
        )
        body = dict(safe.redacted_body)
        data = canonical_json(
            body
            if safe.identity_digest == safe.display_digest
            else ["masked/v1", safe.identity_digest, body]
        )
        key_digest = lease.call(store.put_payload, tenant=lease.tenant, data=data)
        entry = lease.call(
            store.cache_get,
            tenant=lease.tenant,
            namespace=self.namespace,
            key_digest=key_digest,
        )
        if entry is not None:
            return self._hit(entry, data, key_digest)
        recorded = self.runner.run_effect(
            step=step,
            safety_class=EffectClass.MODEL_CALL,
            request=request,
            call=call,
            reserve_micro_usd=reserve_micro_usd,
        )
        result = recorded.result if recorded.result is not None else {}
        lease.call(
            store.cache_put,
            tenant=lease.tenant,
            namespace=self.namespace,
            request_bytes=data,
            response_bytes=canonical_json(
                dict(self.runner.payload_policy.minimize_result(result).redacted_body)
            ),
            source_run_id=lease.run_id,
            source_seq=self._receipt_seq(recorded.effect_key, recorded.attempt),
        )
        return CachedCall(result, False, key_digest)

    def _hit(self, entry: CacheEntry, data: bytes, key_digest: str) -> CachedCall:
        # Sample: Entry bytes equal P-1. Write CACHE_HIT with the source run and receipt seq.
        lease = self.runner.lease
        if entry.request_bytes != data:
            raise AgencoveryError(ErrorCode.CACHE_KEY_COLLISION, key_digest)
        lease.call(
            lease.store.append_engine_event,
            lease.run_id,
            lease.generation,
            tenant=lease.tenant,
            kind=EventKind.CACHE_HIT.value,
            body={
                "namespace": self.namespace,
                "key_digest": key_digest,
                "source_run_id": entry.source_run_id,
                "source_seq": entry.source_seq,
                "entry_digest": entry.entry_digest,
            },
        )
        result: dict[str, Any] = json.loads(entry.response_bytes)
        return CachedCall(result, True, key_digest)

    def _receipt_seq(self, effect_key: str, attempt: int) -> int:
        # Sample: The receipt of lot-1 attempt 1 is event 5. Get 5. No receipt found. Get 0.
        lease = self.runner.lease
        events = lease.call(lease.store.read_events, lease.run_id, tenant=lease.tenant)
        for event in reversed(events):
            if (
                event.kind == EventKind.EFFECT_RECEIPT
                and event.effect_key == effect_key
                and event.attempt == attempt
            ):
                return int(event.seq)
        return 0
