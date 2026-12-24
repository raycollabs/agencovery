import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agencovery.adapters import Session, open_session
from agencovery.engine.effects import EffectResult
from agencovery.model import (
    AgencoveryError,
    DefiniteFailure,
    EffectClass,
    ErrorCode,
    RunState,
    digest_of,
)
from agencovery.store.memory import MemoryStore

TENANT = "T-ACME"
REV = "rev-a1"


class Clock:
    def __init__(self) -> None:
        # Sample: Start at 2026-12-04 10:00:00 UTC. Advance 31 s. Read 10:00:31.
        self.now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


class Broker:
    def __init__(self) -> None:
        # Sample: Book lot-1 with key K1. The ledger holds one row. A second call adds a row.
        self.rows: list[dict[str, Any]] = []

    def book(self, lot: str, shares: int, effect_key: str) -> dict[str, Any]:
        self.rows.append({"lot": lot, "shares": shares, "key": effect_key})
        return {"booking": len(self.rows), "lot": lot}


def make_store() -> tuple[MemoryStore, Clock, str]:
    # Sample: Make run R-TRADE-0042 for T-ACME with a cap of 100000 micro-USD.
    clock = Clock()
    store = MemoryStore(clock=clock)
    run_id = store.create_run(
        tenant=TENANT,
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    return store, clock, run_id


def open_as(store: MemoryStore, worker: str) -> Session:
    session = open_session(store, tenant=TENANT, worker=worker, code_revisions=[REV])
    assert session is not None
    return session


def test_same_step_twice_runs_the_broker_once() -> None:
    # Sample: Call book with step lot-1 two times. The ledger holds 1 row. Both results are equal.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)
    first = book("lot-1", 100)
    second = book("lot-1", 100)
    assert first == second
    assert len(broker.rows) == 1


def test_effect_key_goes_to_the_function_as_idempotency_key() -> None:
    # Sample: Book lot-1. The ledger key is the effect key of the log. It is 64 hex digits.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)
    book("lot-1", 100)
    effects = store.read_effects(session.run_id, tenant=TENANT)
    assert broker.rows[0]["key"] == effects[0].effect_key
    assert len(broker.rows[0]["key"]) == 64


def test_ordinal_steps_give_distinct_keys() -> None:
    # Sample: Book lot-1 and lot-2 with no step. The log holds 2 effect keys. The ledger has 2 rows.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT)(broker.book)
    book("lot-1", 100)
    book("lot-2", 100)
    keys = {r.effect_key for r in store.read_effects(session.run_id, tenant=TENANT)}
    assert len(keys) == 2
    assert len(broker.rows) == 2


def test_step_argument_overrides_the_step_of_one_call() -> None:
    # Sample: Call book with _step "lot-2". The effect key matches the key of step "lot-2".
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT)(broker.book)
    book("lot-2", 100, _step="lot-2")  # type: ignore[call-arg]
    assert broker.rows[0]["key"] == session.runner.key_for("lot-2")


def test_ordinal_call_from_another_thread_is_refused() -> None:
    # Sample: A worker thread books lot-1 with no step. Get BAD_ARGUMENT. The ledger stays empty.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT)(broker.book)
    errors: list[AgencoveryError] = []

    def work() -> None:
        try:
            book("lot-1", 100)
        except AgencoveryError as error:
            errors.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert [e.code for e in errors] == [ErrorCode.BAD_ARGUMENT]
    assert broker.rows == []


def test_result_that_is_not_a_mapping_is_refused() -> None:
    # Sample: A tool returns the number 5. Get BAD_ARGUMENT. The receipt is ERROR.
    store, _, _ = make_store()
    session = open_as(store, "W1")
    bad = session.effect(EffectClass.PURE_READ, step="read-dr-7")(lambda: 5)
    with pytest.raises(AgencoveryError) as caught:
        bad()
    assert caught.value.code == ErrorCode.BAD_ARGUMENT


def test_effect_result_object_carries_the_charge() -> None:
    # Sample: A scripted model call returns EffectResult with charge 20000. The run totals show it.
    store, _, _ = make_store()
    session = open_as(store, "W1")
    ask = session.effect(EffectClass.MODEL_CALL, step="turn-1", reserve_micro_usd=30_000)(
        lambda: EffectResult({"reply": "book lot-1"}, charge_micro_usd=20_000)
    )
    assert ask() == {"reply": "book lot-1"}
    assert store.get_run(session.run_id, tenant=TENANT).charged_micro_usd == 20_000


def test_second_worker_restores_state_and_skips_recorded_effect() -> None:
    # Sample: W1 checkpoints {"turn": 0}, books lot-1 and dies. W2 gets turn 0 and no second call.
    store, clock, _ = make_store()
    broker = Broker()
    first = open_as(store, "W1")
    first.checkpoint({"turn": 0})
    first.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)("lot-1", 100)
    clock.advance(31)
    second = open_as(store, "W2")
    assert second.restored_state() == {"turn": 0}
    book = second.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)
    book("lot-1", 100)
    assert len(broker.rows) == 1


def test_end_marks_the_run_succeeded() -> None:
    # Sample: End R-TRADE-0042 with SUCCEEDED. get_run shows SUCCEEDED.
    store, _, _ = make_store()
    with open_as(store, "W1") as session:
        session.end()
    assert store.get_run(session.run_id, tenant=TENANT).state == RunState.SUCCEEDED


def test_open_session_gives_none_when_no_run_fits() -> None:
    # Sample: Worker of rev-b2 asks for a run of rev-a1. Get None.
    store, _, _ = make_store()
    assert open_session(store, tenant=TENANT, worker="W9", code_revisions=["rev-b2"]) is None


def test_checkpoint_if_due_follows_the_policy() -> None:
    # Sample: After one read, due is False and the result is None. After a booking, C1 is taken.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    read = session.effect(EffectClass.PURE_READ, step="read-dr-7")(lambda: {"rule": "DR-7"})
    read()
    assert session.checkpoint_if_due({"turn": 1}) is None
    session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)("lot-1", 100)
    assert session.checkpoint_if_due({"turn": 2}) is not None


RAW_KEY = "sk-" + "live-ABCDEFGHIJKLMNOPQRSTUV"
RAW_TOKEN = "sk-" + "live-ZYXWVUTSRQPONMLKJIHGFE"


def secret_call(api_key: str, lot: str) -> dict[str, Any]:
    # Sample: Book lot-1 with a raw key. Return a token in the result.
    return {"lot": lot, "token": RAW_TOKEN}


def test_secret_argument_and_result_are_redacted_in_the_log() -> None:
    # Sample: Call with a raw key. The payload text holds no key. The caller still gets a result.
    store, _, _ = make_store()
    session = open_as(store, "W1")
    run = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(secret_call)
    run(RAW_KEY, "lot-1")
    events = store.read_events(session.run_id, tenant=TENANT)
    digests = [e.payload_digest for e in events if e.payload_digest]
    assert digests
    for one in digests:
        assert b"sk-live" not in store.get_payload(one, tenant=TENANT)


def test_refuse_mode_stops_the_effect_before_the_intent() -> None:
    # Sample: A refuse redactor sees a raw key. Get SECRET_FINDING. The log holds no intent.
    from agencovery.redact.rules import RuleRedactor

    store, _, _ = make_store()
    found = open_session(
        store,
        tenant=TENANT,
        worker="W1",
        code_revisions=[REV],
        redactor=RuleRedactor(mode="refuse"),
    )
    assert found is not None
    run = found.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(secret_call)
    with pytest.raises(AgencoveryError) as caught:
        run(RAW_KEY, "lot-1")
    assert caught.value.code == ErrorCode.SECRET_FINDING
    assert store.read_effects(found.run_id, tenant=TENANT) == []


def test_reserved_effect_key_keyword_is_refused_before_the_intent() -> None:
    # Sample: Call book with keyword effect_key. Get BAD_ARGUMENT. The log holds no effect.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    book = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)
    with pytest.raises(AgencoveryError) as caught:
        book("lot-1", 100, effect_key="X")  # type: ignore[call-arg]
    assert caught.value.code == ErrorCode.BAD_ARGUMENT
    assert store.read_effects(session.run_id, tenant=TENANT) == []


def test_secret_is_absent_from_the_sqlite_file_and_wal(tmp_path: Any) -> None:
    # Sample: Book lot-1 with a raw key in SQLite. Neither agc.db nor agc.db-wal holds the key.
    from agencovery.store.sqlite import SqliteStore

    path = tmp_path / "agc.db"
    store = SqliteStore(str(path), clock=Clock())
    store.create_run(
        tenant=TENANT,
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    session = open_session(store, tenant=TENANT, worker="W1", code_revisions=[REV])
    assert session is not None
    run = session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(secret_call)
    run(RAW_KEY, "lot-1")
    for one in tmp_path.glob("agc.db*"):
        data = one.read_bytes()
        assert b"sk-live-ABCDEF" not in data
        assert b"sk-live-ZYXWVU" not in data


def test_second_worker_with_another_redactor_is_refused_and_books_once() -> None:
    # Sample: W1 books lot-1 and dies. W2 has other known values. W2 raises BAD_ARGUMENT. 1 row.
    from agencovery.redact.rules import RuleRedactor

    store, clock, _ = make_store()
    broker = Broker()
    first = open_as(store, "W1")
    first.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)("lot-1", 100)
    clock.advance(31)
    other = RuleRedactor(known=frozenset({"acct-pin-778899"}))
    second = open_session(store, tenant=TENANT, worker="W2", code_revisions=[REV], redactor=other)
    assert second is not None
    book = second.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)
    with pytest.raises(AgencoveryError) as caught:
        book("lot-1", 100)
    assert (caught.value.code, caught.value.detail) == (ErrorCode.BAD_ARGUMENT, "redactor")
    assert len(broker.rows) == 1


def test_second_worker_with_the_same_redactor_resumes() -> None:
    # Sample: W1 and W2 use the default redactor. W2 repeats lot-1. 1 row. No refusal.
    store, clock, _ = make_store()
    broker = Broker()
    first = open_as(store, "W1")
    first.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)("lot-1", 100)
    clock.advance(31)
    second = open_as(store, "W2")
    second.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(broker.book)("lot-1", 100)
    assert len(broker.rows) == 1


def test_refuse_mode_secret_result_keeps_the_receipt_and_calls_once() -> None:
    # Sample: A tool returns a token. Refuse mode raises. A second call makes no new call.
    from agencovery.redact.rules import RuleRedactor

    store, _, _ = make_store()
    calls: list[int] = []

    def tool() -> dict[str, Any]:
        calls.append(1)
        return {"lot": "lot-1", "token": RAW_TOKEN}

    found = open_session(
        store,
        tenant=TENANT,
        worker="W1",
        code_revisions=[REV],
        redactor=RuleRedactor(mode="refuse"),
    )
    assert found is not None
    run = found.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-1")(tool)
    with pytest.raises(AgencoveryError) as caught:
        run()
    assert caught.value.code == ErrorCode.SECRET_FINDING
    again = run()
    assert len(calls) == 1
    assert RAW_TOKEN not in str(again)
    effects = store.read_effects(found.run_id, tenant=TENANT)
    assert [e.outcome.value for e in effects if e.outcome] == ["OK"]


def test_secret_ref_argument_is_logged_as_a_handle() -> None:
    # Sample: Pass SecretRef("broker-key") to book. The tool gets the ref. The log holds the handle.
    from agencovery.redact.rules import SecretRef

    store, _, _ = make_store()
    seen: list[Any] = []

    def tool(handle: Any, lot: str) -> dict[str, Any]:
        seen.append(handle)
        return {"lot": lot}

    session = open_as(store, "W1")
    session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(tool)(
        SecretRef("broker-key"), "lot-1"
    )
    assert seen == [SecretRef("broker-key")]
    events = store.read_events(session.run_id, tenant=TENANT)
    texts = [
        store.get_payload(e.payload_digest, tenant=TENANT).decode()
        for e in events
        if e.payload_digest
    ]
    assert any("secretref:broker-key" in t for t in texts)


def test_checkpoint_state_is_redacted() -> None:
    # Sample: Checkpoint {"api_key": "<raw>"}. The stored state holds [REDACTED] and no raw value.
    store, _, _ = make_store()
    session = open_as(store, "W1")
    session.checkpoint({"turn": 1, "api_key": RAW_KEY})
    run_id = session.run_id
    for e in store.read_events(run_id, tenant=TENANT):
        if e.payload_digest:
            assert RAW_KEY.encode() not in store.get_payload(e.payload_digest, tenant=TENANT)


def note_kinds(store: MemoryStore, run_id: str) -> list[str]:
    # Sample: A run holds 2 notes. Get their app_kind names in order.
    return [
        str(e.body.get("app_kind"))
        for e in store.read_events(run_id, tenant=TENANT)
        if e.kind == "NOTE"
    ]


def test_redactor_mismatch_leaves_a_note_for_the_operator() -> None:
    # Sample: W2 is refused for another redactor. The log holds one adapter.redactor_mismatch note.
    from agencovery.redact.rules import RuleRedactor

    store, clock, _ = make_store()
    first = open_as(store, "W1")
    first.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(Broker().book)("lot-1", 100)
    clock.advance(31)
    other = RuleRedactor(known=frozenset({"acct-pin-778899"}))
    second = open_session(store, tenant=TENANT, worker="W2", code_revisions=[REV], redactor=other)
    assert second is not None
    book = second.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(Broker().book)
    for _ in range(2):
        with pytest.raises(AgencoveryError):
            book("lot-1", 100)
    kinds = note_kinds(store, first.run_id)
    assert kinds.count("adapter.redactor_mismatch") == 1


def test_secret_result_in_refuse_mode_leaves_a_finding_note() -> None:
    # Sample: Refuse mode sees a token in a result. The log holds a note with the label, no value.
    from agencovery.redact.rules import RuleRedactor

    store, _, _ = make_store()
    found = open_session(
        store,
        tenant=TENANT,
        worker="W1",
        code_revisions=[REV],
        redactor=RuleRedactor(mode="refuse"),
    )
    assert found is not None
    run = found.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(
        lambda: {"lot": "lot-1", "token": RAW_TOKEN}
    )
    with pytest.raises(AgencoveryError):
        run()
    assert "adapter.secret_finding" in note_kinds(store, found.run_id)
    notes = [e.body for e in store.read_events(found.run_id, tenant=TENANT) if e.kind == "NOTE"]
    assert RAW_TOKEN not in str(notes)


def test_adapter_unsafe_timeout_is_not_retried() -> None:
    # Sample: Book lot-1 as unsafe. The broker books, then raises TimeoutError. Call again. 1 row.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")

    def tool(lot: str, shares: int) -> dict[str, Any]:
        broker.book(lot, shares, "k")
        raise TimeoutError("broker")

    wrapped = session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-1")(tool)
    with pytest.raises(TimeoutError):
        wrapped("lot-1", 100)
    with pytest.raises(AgencoveryError) as caught:
        wrapped("lot-1", 100)
    assert caught.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
    assert len(broker.rows) == 1


def test_adapter_a2a_call_that_raises_stays_open() -> None:
    # Sample: Send a task to agent A-2 as A2A_CALL. The call raises OSError. Send again. 1 request.
    store, _, _ = make_store()
    sent: list[str] = []
    session = open_as(store, "W1")

    def send(task: str) -> dict[str, Any]:
        sent.append(task)
        raise OSError("connection reset")

    wrapped = session.effect(EffectClass.A2A_CALL, step="task-1")(send)
    with pytest.raises(OSError):
        wrapped("price B-77")
    with pytest.raises(AgencoveryError) as caught:
        wrapped("price B-77")
    assert caught.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
    assert sent == ["price B-77"]


def test_adapter_definite_failure_allows_a_retry() -> None:
    # Sample: The broker refuses lot-1 with DefiniteFailure. Call again. The second call books.
    store, _, _ = make_store()
    broker = Broker()
    session = open_as(store, "W1")
    refuse = [True]

    def tool(lot: str, shares: int) -> dict[str, Any]:
        if refuse.pop() if refuse else False:
            raise DefiniteFailure("refused")
        return broker.book(lot, shares, "k")

    wrapped = session.effect(EffectClass.EXTERNAL_UNSAFE, step="lot-1")(tool)
    with pytest.raises(DefiniteFailure):
        wrapped("lot-1", 100)
    assert wrapped("lot-1", 100)["lot"] == "lot-1"
    assert len(broker.rows) == 1


def test_direct_effect_runner_redacts_both_bodies() -> None:
    # Sample: Send a key. Receive a token. Check zero raw values in both payloads.
    from agencovery.engine.effects import EffectResult, EffectRunner
    from agencovery.engine.lease import LeaseKeeper

    store, _, run_id = make_store()
    claim = store.claim(tenant=TENANT, worker="W1", code_revisions=[REV], lease_seconds=30)
    assert claim is not None
    runner = EffectRunner(LeaseKeeper(store, tenant=TENANT, run_id=run_id, generation=1))
    runner.run_effect(
        step="s1",
        safety_class=EffectClass.MODEL_CALL,
        request={"api_key": RAW_KEY},
        call=lambda _key: EffectResult({"token": RAW_TOKEN}),
    )
    digests = [
        e.payload_digest for e in store.read_events(run_id, tenant=TENANT) if e.payload_digest
    ]
    blobs = [store.get_payload(d, tenant=TENANT) for d in digests]
    assert len(blobs) == 2
    assert all(RAW_KEY.encode() not in blob and RAW_TOKEN.encode() not in blob for blob in blobs)


def test_direct_model_cache_redacts_both_bodies() -> None:
    # Sample: Cache two keys. Check separate entries and zero raw tokens.
    from agencovery.engine.cache import ModelCache
    from agencovery.engine.effects import EffectResult, EffectRunner
    from agencovery.engine.lease import LeaseKeeper

    store, _, run_id = make_store()
    claim = store.claim(tenant=TENANT, worker="W1", code_revisions=[REV], lease_seconds=30)
    assert claim is not None
    runner = EffectRunner(LeaseKeeper(store, tenant=TENANT, run_id=run_id, generation=1))
    cache = ModelCache(runner, namespace="ns1")
    cached = cache.call(
        step="s1",
        request={"api_key": RAW_KEY},
        call=lambda _key: EffectResult({"token": RAW_TOKEN}),
    )
    assert RAW_KEY.encode() not in store.get_payload(cached.key_digest, tenant=TENANT)
    entry = store.cache_get(tenant=TENANT, namespace="ns1", key_digest=cached.key_digest)
    assert entry and RAW_TOKEN.encode() not in entry.response_bytes
    other = cache.call(
        step="s2", request={"api_key": RAW_KEY + "2"}, call=lambda _: EffectResult({})
    )
    assert not other.hit and cached.key_digest != other.key_digest
