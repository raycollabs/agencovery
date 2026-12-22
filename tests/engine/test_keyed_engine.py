from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from engine_support import PRINCIPAL, REQUESTER, REV, TENANT, Clock

from agencovery.engine.checkpoint import Checkpointer
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.recovery import recover
from agencovery.model import (
    EffectClass,
    EventKind,
    RunState,
    canonical_json,
    digest_of,
    payload_address,
    sha256_hex,
)
from agencovery.testing.tamper import TamperMemoryStore, TamperSqliteStore

KEY = b"k-acme-0001-0123456789abcdef0123"


@pytest.fixture
def opened() -> Iterator[list[Any]]:
    # Sample: A test opens a SQLite store. The file closes after the test.
    stores: list[Any] = []
    yield stores
    for store in stores:
        store.close()


def make_store(kind: str, work: Path, keyed: bool) -> tuple[Any, Clock]:
    # Sample: Make a memory or SQLite store for T-ACME. With keyed True the tenant has a key.
    clock = Clock()
    keys = {TENANT: KEY} if keyed else None
    if kind == "memory":
        return TamperMemoryStore(clock=clock, payload_keys=keys), clock
    return TamperSqliteStore(str(work / "keyed.db"), clock=clock, payload_keys=keys), clock


def new_run(store: Any) -> str:
    # Sample: Create run B-77 for T-ACME with a cap of 100000 micro-USD.
    run_id: str = store.create_run(
        tenant=TENANT,
        request_key="B-77",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester=REQUESTER,
        principal=PRINCIPAL,
    )
    return run_id


def run_kill_and_recover(
    kind: str, work: Path, keyed: bool, opened: list[Any]
) -> tuple[Any, str, list[str]]:
    # Sample: W1 books lot 1, takes C1, books lot 2, dies. W2 repeats lot 2. End SUCCEEDED.
    store, clock = make_store(kind, work, keyed)
    if kind == "sqlite":
        opened.append(store)
    run_id = new_run(store)
    claim = store.claim(tenant=TENANT, worker="W1", code_revisions=[REV], lease_seconds=30)
    lease = LeaseKeeper(
        store,
        tenant=TENANT,
        run_id=run_id,
        generation=claim.run.generation,
        sleep=lambda _s: None,
    )
    runner = EffectRunner(lease)
    calls: list[str] = []

    def book(active: EffectRunner, lot: int) -> Any:
        def call(key: str) -> EffectResult:
            calls.append(key)
            return EffectResult({"booking": "B-77", "lot": lot, "shares": 100})

        return active.run_effect(
            step=f"lot-{lot}",
            safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
            request={"order": "B-77", "lot": lot, "shares": 100},
            call=call,
        )

    book(runner, 1)
    Checkpointer(runner).take({"turn": 1})
    book(runner, 2)
    clock.advance(31)
    result = recover(store, tenant=TENANT, worker="W2", code_revisions=[REV])
    assert result is not None and result.running and result.runner is not None
    again = book(result.runner, 2)
    assert again.memo_hit and len(calls) == 2
    store.end(run_id, result.lease.generation, tenant=TENANT, state=RunState.SUCCEEDED, code=None)
    return store, run_id, calls


class TestKeyedEngine:
    def test_keyed_tenant_survives_a_kill_after_a_checkpoint(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Keyed T-ACME. W1 books lot 1, takes C1, dies. W2 restores C1 and ends SUCCEEDED.
        store, run_id, _ = run_kill_and_recover(store_kind, work, True, opened)
        assert store.get_run(run_id, tenant=TENANT).state == RunState.SUCCEEDED
        kinds = [e.kind for e in store.read_events(run_id, tenant=TENANT)]
        assert EventKind.RESTORED.value in kinds and EventKind.RESUMED.value in kinds

    def test_keyed_tenant_stores_the_hmac_address_in_the_checkpoint_and_receipt(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Keyed T-ACME. The C1 payload digest is the HMAC of the state, not its SHA-256.
        store, run_id, _ = run_kill_and_recover(store_kind, work, True, opened)
        state = canonical_json({"turn": 1})
        checkpoint = store.latest_checkpoint(run_id, tenant=TENANT)
        assert checkpoint.state_payload_digest == payload_address(state, KEY)
        assert checkpoint.state_payload_digest != sha256_hex(state)
        receipt = [
            e for e in store.read_events(run_id, tenant=TENANT) if e.kind == "EFFECT_RECEIPT"
        ]
        result = canonical_json({"booking": "B-77", "lot": 1, "shares": 100})
        assert receipt[0].body["result_digest"] == payload_address(result, KEY)

    def test_unkeyed_tenant_keeps_the_plain_digest(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Unkeyed T-ACME. The C1 payload digest and the receipt digest are plain SHA-256.
        store, run_id, _ = run_kill_and_recover(store_kind, work, False, opened)
        assert store.get_run(run_id, tenant=TENANT).state == RunState.SUCCEEDED
        state = canonical_json({"turn": 1})
        checkpoint = store.latest_checkpoint(run_id, tenant=TENANT)
        assert checkpoint.state_payload_digest == sha256_hex(state)
        receipt = [
            e for e in store.read_events(run_id, tenant=TENANT) if e.kind == "EFFECT_RECEIPT"
        ]
        assert receipt[0].body["result_digest"] == sha256_hex(
            canonical_json({"booking": "B-77", "lot": 1, "shares": 100})
        )


class TestKeyedUnknownResolution:
    def test_probe_result_of_a_keyed_tenant_uses_the_store_address(
        self, work: Path, store_kind: str, opened: list[Any]
    ) -> None:
        # Sample: Keyed T-ACME. Email E-9 is open. The probe finds it. The result digest is HMAC.
        from agencovery.engine.fold import FoldedEffect
        from agencovery.engine.unknown import _settle
        from agencovery.model import Decision, EffectState

        store, _ = make_store(store_kind, work, True)
        if store_kind == "sqlite":
            opened.append(store)
        run_id = new_run(store)
        claim = store.claim(tenant=TENANT, worker="W1", code_revisions=[REV], lease_seconds=30)
        key = "e9" * 32
        store.write_intent(
            run_id,
            claim.run.generation,
            tenant=TENANT,
            effect_key=key,
            attempt=1,
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            request_digest=digest_of({"mail": "E-9"}),
            request_payload_digest=None,
            reserve_micro_usd=0,
        )
        lease = LeaseKeeper(store, tenant=TENANT, run_id=run_id, generation=claim.run.generation)
        effect = FoldedEffect(
            key,
            1,
            EffectClass.EXTERNAL_UNSAFE,
            digest_of({"mail": "E-9"}),
            None,
            0,
            3,
            EffectState.INTENT,
        )
        _settle(lease, effect, Decision.HAPPENED, result={"mail": "E-9", "sent": True})
        resolved = [
            e for e in store.read_events(run_id, tenant=TENANT) if e.kind == "EFFECT_RESOLVED"
        ]
        want = payload_address(canonical_json({"mail": "E-9", "sent": True}), KEY)
        assert resolved[0].body["result_digest"] == want
