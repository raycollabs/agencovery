from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from engine_support import PRINCIPAL, REQUESTER, REV, TENANT, Clock

from agencovery.engine.cache import ModelCache
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import (
    AgencoveryError,
    ErrorCode,
    EventKind,
    canonical_json,
    digest_of,
    payload_address,
)
from agencovery.testing.tamper import TamperMemoryStore, TamperSqliteStore

KEY = b"k-acme-0001-0123456789abcdef0123"
PROMPT = {"model": "m-1", "temperature": 0, "prompt": "Book 100 shares of B-77 as lot 1"}
ANSWER = {"text": "Booked lot 1 of B-77"}
SPACE = "replay"


@pytest.fixture
def opened() -> Iterator[list[Any]]:
    # Sample: A test opens a SQLite store. The file closes after the test.
    stores: list[Any] = []
    yield stores
    for store in stores:
        store.close()


class Model:
    # Sample: Count the calls. Two calls with prompt P-1 give a count of 2.
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def __call__(self, _key: str) -> EffectResult:
        self.calls += 1
        if self.fail:
            raise TimeoutError("provider timeout")
        return EffectResult(dict(ANSWER), charge_micro_usd=1200)


def open_store(kind: str, work: Path, opened: list[Any], keyed: bool = False) -> Any:
    # Sample: Open a memory or SQLite store. With keyed True, T-ACME has a key.
    keys = {TENANT: KEY} if keyed else None
    if kind == "memory":
        return TamperMemoryStore(clock=Clock(), payload_keys=keys)
    store = TamperSqliteStore(str(work / "cache.db"), clock=Clock(), payload_keys=keys)
    opened.append(store)
    return store


def start(store: Any, request_key: str) -> ModelCache:
    # Sample: Create run B-77 and claim it as W1. Get a cache in namespace "replay".
    run_id = store.create_run(
        tenant=TENANT,
        request_key=request_key,
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester=REQUESTER,
        principal=PRINCIPAL,
    )
    claim = store.claim(tenant=TENANT, worker="W1", code_revisions=[REV], lease_seconds=30)
    lease = LeaseKeeper(
        store,
        tenant=TENANT,
        run_id=run_id,
        generation=claim.run.generation,
        sleep=lambda _s: None,
    )
    return ModelCache(EffectRunner(lease), namespace=SPACE)


def ask(cache: ModelCache, model: Model, step: str, request: dict[str, Any] = PROMPT) -> Any:
    # Sample: Ask prompt P-1 in step "turn-1". Get the answer and the hit flag.
    return cache.call(step=step, request=request, call=model, reserve_micro_usd=2000)


def events_of(store: Any, cache: ModelCache, kind: EventKind) -> list[Any]:
    # Sample: Read the log of the run. Keep the events of one kind.
    lease = cache.runner.lease
    events = store.read_events(lease.run_id, tenant=TENANT)
    return [e for e in events if e.kind == kind.value]


class CacheTests:
    def test_second_identical_call_hits_cache(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Ask P-1 in turn-1. Ask P-1 in turn-2. The model runs 1 time. One CACHE_HIT.
        store = open_store(store_kind, work, opened)
        cache, model = start(store, "B-77"), Model()
        first = ask(cache, model, "turn-1")
        second = ask(cache, model, "turn-2")
        assert (first.hit, second.hit, model.calls) == (False, True, 1)
        assert second.result == ANSWER
        hits = events_of(store, cache, EventKind.CACHE_HIT)
        assert len(hits) == 1
        assert hits[0].body["source_run_id"] == cache.runner.lease.run_id
        assert hits[0].body["namespace"] == SPACE and hits[0].body["source_seq"] > 0
        store.verify_chain(cache.runner.lease.run_id, tenant=TENANT)

    def test_other_prompt_and_other_namespace_miss(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Ask P-1, then P-2 with lot 2. Then ask P-1 in "tests". The model runs 3 times.
        store = open_store(store_kind, work, opened)
        cache, model = start(store, "B-77"), Model()
        ask(cache, model, "turn-1")
        ask(cache, model, "turn-2", {**PROMPT, "prompt": "Book 100 shares of B-77 as lot 2"})
        ask(ModelCache(cache.runner, namespace="tests"), model, "turn-3")
        assert model.calls == 3

    def test_second_run_of_same_tenant_hits_the_entry_of_the_first(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Run A asks P-1 and ends. Run B asks P-1. The model runs 1 time. Source is run A.
        store = open_store(store_kind, work, opened)
        first, model = start(store, "B-77"), Model()
        ask(first, model, "turn-1")
        store.end(
            first.runner.lease.run_id,
            first.runner.lease.generation,
            tenant=TENANT,
            state="SUCCEEDED",
            code=None,
        )
        second = start(store, "B-78")
        again = ask(second, model, "turn-1")
        assert again.hit and model.calls == 1
        hit = events_of(store, second, EventKind.CACHE_HIT)[0]
        assert hit.body["source_run_id"] == first.runner.lease.run_id

    def test_keyed_tenant_uses_the_hmac_key_digest(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: T-ACME has a key. Ask P-1 two times. The hit holds the HMAC digest of P-1.
        store = open_store(store_kind, work, opened, keyed=True)
        cache, model = start(store, "B-77"), Model()
        ask(cache, model, "turn-1")
        second = ask(cache, model, "turn-2")
        expected = payload_address(canonical_json(PROMPT), KEY)
        assert second.key_digest == expected
        hit = events_of(store, cache, EventKind.CACHE_HIT)[0]
        assert hit.body["key_digest"] == expected
        assert expected != payload_address(canonical_json(PROMPT))

    def test_error_is_not_cached(self, work: Path, store_kind: str, opened: list[Any]) -> None:
        # Sample: The model times out on P-1. Ask P-1 again with a good model. It runs. No hit.
        store = open_store(store_kind, work, opened)
        cache = start(store, "B-77")
        bad = Model(fail=True)
        with pytest.raises(TimeoutError):
            ask(cache, bad, "turn-1")
        good = Model()
        result = ask(cache, good, "turn-2")
        assert (result.hit, good.calls) == (False, 1)
        assert events_of(store, cache, EventKind.CACHE_HIT) == []

    def test_changed_entry_bytes_give_collision_and_no_use(
        self, work: Path, store_kind: str, opened: list[Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: The store returns other request bytes for P-1. Raise CACHE_KEY_COLLISION. No call.
        store = open_store(store_kind, work, opened)
        cache, model = start(store, "B-77"), Model()
        ask(cache, model, "turn-1")
        original = store.cache_get

        def altered(**kwargs: Any) -> Any:
            return replace(original(**kwargs), request_bytes=b'{"prompt":"other"}')

        monkeypatch.setattr(store, "cache_get", altered)
        with pytest.raises(AgencoveryError) as caught:
            ask(cache, model, "turn-2")
        assert caught.value.code == ErrorCode.CACHE_KEY_COLLISION
        assert model.calls == 1 and events_of(store, cache, EventKind.CACHE_HIT) == []

    def test_revoked_entry_is_a_miss(self, work: Path, store_kind: str, opened: list[Any]) -> None:
        # Sample: Ask P-1. U-OPS revokes the entry. Ask P-1 again. The model runs 2 times.
        store = open_store(store_kind, work, opened)
        cache, model = start(store, "B-77"), Model()
        first = ask(cache, model, "turn-1")
        revoked = store.cache_revoke(
            tenant=TENANT,
            namespace=SPACE,
            key_digest=first.key_digest,
            actor="U-OPS",
            reason="bad answer",
        )
        again = ask(cache, model, "turn-2")
        assert revoked and not again.hit and model.calls == 2


TestCacheTests = CacheTests
