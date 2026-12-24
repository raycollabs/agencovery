import json
import secrets
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from agencovery.engine.anchor import (
    DIGEST_FORMAT,
    AnchorCoordinator,
    FakeAnchorSink,
    verify_anchor,
    verify_signature,
)
from agencovery.engine.dispatch import (
    ControlledDispatcher,
    FakeFencingGateway,
    LegacyCallbackAdapter,
    ReadOnlyCancelSignal,
)
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.engine.sqlite_anchor import SqliteAnchorSink
from agencovery.model import (
    AgencoveryError,
    AnchorStatus,
    ClaimScope,
    DispatchContext,
    ErrorCode,
    RecoveryAssessment,
    digest_of,
)

D = digest_of({"lot": 1})
CTX = DispatchContext("T-A", "R1", "O1", "E1", "K1", "lot", "reserve", D, 1, 1)
ROW = {
    "tenantRef": "T-A",
    "runId": "R1",
    "seq": 4,
    "chainDigest": D,
    "checkpointAt": "2026-01-01T00:00:00Z",
    "digestFormat": DIGEST_FORMAT,
}


@pytest.mark.parametrize("change", [{"operation_id": ""}, {"attempt": 0}, {"generation": -1}])
def test_invalid_dispatch(change):
    with pytest.raises(AgencoveryError) as exc:
        replace(CTX, **change)
    assert exc.value.code == ErrorCode.BAD_ARGUMENT


@pytest.mark.parametrize(
    "change",
    [
        {"runId": ""},
        {"reasonCode": ""},
        {"generation": -1},
        {"evidenceRevision": -1},
        {"safeNextActions": [1]},
    ],
)
def test_invalid_assessment(change):
    data = json.loads(
        (Path(__file__).parent / "fixtures/recovery_contracts.json").read_text(encoding="utf8")
    )
    raw = next(iter(data["assessments"].values()))
    with pytest.raises(AgencoveryError) as exc:
        RecoveryAssessment.from_dict(raw | change)
    assert exc.value.code == ErrorCode.BAD_ARGUMENT


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"schemaVersion": "invalid"}, ErrorCode.SCHEMA_VERSION_UNKNOWN),
        ({"tenants": [1]}, ErrorCode.BAD_ARGUMENT),
    ],
)
def test_invalid_scope(change, code):
    with pytest.raises(AgencoveryError) as exc:
        ClaimScope.from_dict(ClaimScope.single("T-A").to_dict() | change)
    assert exc.value.code == code


@pytest.fixture(params=["memory", "sqlite"])
def sink(request, tmp_path):
    if request.param == "memory":
        return FakeAnchorSink()
    return SqliteAnchorSink(
        tmp_path / "audit.db", signer_id="test", keys={"v1": secrets.token_bytes(32)}, active="v1"
    )


def test_sink(sink):
    first = sink.append(ROW)
    assert sink.append(ROW) == first
    assert sink.get_receipt("T-A", "R1", 4) == first
    assert sink.get_receipt("T-A", "R1", 2) is None
    with pytest.raises(AgencoveryError) as exc:
        sink.append(ROW | {"chainDigest": digest_of({"lot": 2})})
    assert exc.value.code == ErrorCode.ANCHOR_MISMATCH
    with pytest.raises(AgencoveryError) as exc:
        sink.append(ROW | {"seq": 3})
    assert exc.value.code == ErrorCode.ANCHOR_ROLLBACK
    assert sink.list_receipts("T-A", "R1") == [first]


def test_invalid_storage(tmp_path):
    with pytest.raises(AgencoveryError) as exc:
        SqliteAnchorSink(tmp_path / "audit.db", signer_id="test", keys={}, active="missing")
    assert exc.value.code == ErrorCode.BAD_ARGUMENT
    sink = SqliteAnchorSink(
        tmp_path / "audit.db", signer_id="test", keys={"v1": secrets.token_bytes(32)}, active="v1"
    )
    with pytest.raises(AgencoveryError) as exc:
        sink.append(ROW | {"digestFormat": "unknown"})
    assert exc.value.code == ErrorCode.BAD_ARGUMENT
    assert sink.list_receipts("T-A", "R1") == []


def test_negative_sequence():
    with pytest.raises(AgencoveryError) as exc:
        replace(FakeAnchorSink().append(ROW), seq=-1)
    assert exc.value.code == ErrorCode.BAD_ARGUMENT


def test_wrong_signer():
    sink = FakeAnchorSink()
    receipt = sink.append(ROW)
    assert not verify_signature(receipt, {})

    def check(keys):
        return verify_anchor(
            sink, tenant_ref="T-A", run_id="R1", seq=4, local_chain_digest=D, keys=keys
        ).status

    assert check({}) == AnchorStatus.ANCHOR_UNVERIFIED
    assert check({"v1": secrets.token_bytes(32)}) == AnchorStatus.ANCHOR_MISMATCH
    sink.rotate_key("v2", secrets.token_bytes(32))
    assert check(sink.keys) == AnchorStatus.ANCHORED


def test_wrong_receipt():
    sink = Mock()
    sink.get_receipt.return_value = sink.append.return_value = FakeAnchorSink().append(
        ROW | {"tenantRef": "T-B"}
    )
    assert (
        verify_anchor(sink, tenant_ref="T-A", run_id="R1", seq=4, local_chain_digest=D).status
        == AnchorStatus.ANCHOR_MISMATCH
    )
    coord = AnchorCoordinator(sink, cadence_events=4)
    assert (
        coord.maybe_checkpoint(
            tenant_ref="T-A", run_id="R1", seq=4, chain_digest=D, now=datetime.now(UTC)
        )
        is None
    )
    assert coord.alerts and not coord.last_anchored_seq


def test_empty_history(sink):
    store = Mock()
    store.read_events.return_value = []
    coord = AnchorCoordinator(sink)

    def save():
        return coord.checkpoint_run(store, tenant="T-A", run_id="R1", now=datetime.now(UTC))

    assert save() is None
    sink.append(ROW)
    with pytest.raises(AgencoveryError) as exc:
        save()
    assert exc.value.code == ErrorCode.ANCHOR_MISMATCH
    store.read_events.return_value = [Mock(seq=2)]
    with pytest.raises(AgencoveryError) as exc:
        save()
    assert exc.value.code == ErrorCode.CHAIN_BROKEN


def test_cadence(sink):
    coord = AnchorCoordinator(sink, cadence_events=4)

    def save(seq):
        return coord.maybe_checkpoint(
            tenant_ref="T-A", run_id="R1", seq=seq, chain_digest=D, now=datetime.now(UTC)
        )

    assert save(3) is None
    assert coord.check_coverage("T-A", "R1", 3) == AnchorStatus.ANCHOR_UNVERIFIED
    assert save(4)
    assert coord.check_coverage("T-A", "R1", 5) == AnchorStatus.ANCHORED


def test_signal():
    lease = LeaseKeeper(
        Mock(), tenant="T-A", run_id="R1", generation=1, monotonic=lambda: 10, deadline_monotonic=10
    )
    signal = ReadOnlyCancelSignal.from_lease(lease, deadline_monotonic=20)
    assert signal.deadline_monotonic == 10
    assert signal.wait(1) and signal.wait()
    assert lease.wait_cancel() and lease.lost
    assert not lease.heartbeat_once()
    other = LeaseKeeper(Mock(), tenant="T-A", run_id="R2", generation=1)
    assert other.remaining_seconds() is None and not other.wait_cancel(0)
    other.cancel()
    assert other.wait_cancel(0)


def test_unfenced_replay():
    gateway = FakeFencingGateway(supports_fencing=False)
    dispatcher = ControlledDispatcher(gateway)
    signal = ReadOnlyCancelSignal(threading.Event())
    first = dispatcher.dispatch(CTX, {}, signal)
    assert dispatcher.dispatch(replace(CTX, generation=2), {}, signal) == first
    assert gateway.accepted == 1


def test_legacy_failure():
    def fail(key, body):
        raise TimeoutError("lost receipt")

    with pytest.raises(TimeoutError, match="lost receipt"):
        LegacyCallbackAdapter(fail).send(
            CTX, {}, ReadOnlyCancelSignal(threading.Event()), timeout_seconds=5
        )


def test_policy():
    fields = {"default": frozenset({"lots"})}
    policy = PayloadPolicy(approved_replay_fields=fields, required_replay_fields=fields)
    data = {"lots": [{"qty": 1}, None]}
    assert policy.check_replay_safe(policy.minimize_request(data)) == data
    with pytest.raises(AgencoveryError) as exc:
        policy.minimize_request({"lots": [{"password": "hidden"}]})
    assert exc.value.code == ErrorCode.UNSAFE_PAYLOAD
    assert policy.minimize_result(42).redacted_body == {"value": 42}


@pytest.mark.parametrize("raw", [[], {"qty": 1.5}])
def test_invalid_input(raw):
    with pytest.raises(AgencoveryError) as exc:
        PayloadPolicy().minimize_request(raw)
    assert exc.value.code == (
        ErrorCode.UNSAFE_PAYLOAD if raw == [] else ErrorCode.FLOAT_IN_HASHED_BODY
    )


@pytest.mark.parametrize(
    ("mode", "status", "definitive"),
    [
        ("inconclusive", "UNKNOWN", False),
        ("not_found_ambiguous", "NOT_FOUND", False),
        ("not_found_definitive", "NOT_FOUND", True),
        ("auto", "NOT_FOUND", False),
    ],
)
def test_lookup(mode, status, definitive):
    from agencovery.engine.reconciliation import FakeIdempotentProvider

    probe = FakeIdempotentProvider(probe_mode=mode).lookup("K1")
    assert probe.status.value == status
    assert probe.result["definitive"] is definitive


def test_expiry():
    from agencovery.engine.reconciliation import FakeIdempotentProvider

    provider = FakeIdempotentProvider(supports_fencing=False)
    provider.submit(CTX, {"lot": 1})
    with pytest.raises(AgencoveryError) as exc:
        provider.submit(replace(CTX, input_identity_digest=digest_of({"lot": 2})), {"lot": 2})
    assert exc.value.code == ErrorCode.OPERATION_CONFLICT
    provider.expire_idempotency_key("K1")
    with pytest.raises(AgencoveryError) as exc:
        provider.submit(CTX, {"lot": 1})
    assert exc.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN
    assert provider.accepted == 1


@pytest.mark.parametrize(
    ("state", "outcome", "decision", "expected"),
    [
        ("RECEIPTED", "OK", None, "SUCCEEDED"),
        ("RECEIPTED", "ERROR", None, "FAILED"),
        ("RESOLVED", None, "HAPPENED", "SUCCEEDED"),
        ("RESOLVED", None, "NOT_HAPPENED", "FAILED"),
        ("RESOLVED", None, "HELD_UNKNOWN", "UNKNOWN"),
        ("INTENT", None, None, "UNKNOWN"),
    ],
)
def test_projection(state, outcome, decision, expected):
    from agencovery.engine.outcome_view import assess_effect
    from agencovery.model import (
        Decision,
        EffectClass,
        EffectRecord,
        EffectState,
        Outcome,
        Reservation,
    )

    run = Mock(tenant="T-A", run_id="R1", generation=1, last_seq=5)
    effect = EffectRecord(
        "R1",
        "E1",
        1,
        EffectClass.EXTERNAL_UNSAFE,
        D,
        EffectState(state),
        0,
        0,
        Reservation.HELD,
        outcome=Outcome(outcome) if outcome else None,
        decision=Decision(decision) if decision else None,
    )
    assert assess_effect(run, effect).outcome.value == expected


def test_lost():
    from agencovery.engine.outcome_view import assess_effect

    run = Mock(tenant="T-A", run_id="R1", generation=1, last_seq=5)
    assert assess_effect(run, None).outcome.value == "PENDING"
    assert assess_effect(run, None, lost_ownership=True).outcome.value == "LOST_OWNERSHIP"
