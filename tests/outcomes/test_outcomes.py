from pathlib import Path
from typing import Any

import pytest

from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.fold import FoldView, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.outcome_view import assess_effect
from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents
from agencovery.model import (
    AgencoveryError,
    EffectClass,
    EffectState,
    ErrorCode,
    ProbeResult,
    ProbeStatus,
    RecoveryOutcome,
    RunState,
    digest_of,
)
from agencovery.redact.rules import RuleRedactor
from agencovery.store.memory import MemoryStore
from agencovery.testing.clock import FileClock

REV = "rev-g4"


def _setup(tmp_path: Path) -> tuple[MemoryStore, str, LeaseKeeper]:
    clock = FileClock(tmp_path / "clock")
    store = MemoryStore(clock)
    run_id = store.create_run(
        tenant="T-ACME",
        request_key="O417",
        spec_digest=digest_of({"spec": "O417"}),
        pins={},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="req",
        principal="prin",
    )
    claim = store.claim(tenant="T-ACME", worker="W1", code_revisions=[REV])
    assert claim is not None
    lease = LeaseKeeper(store, tenant="T-ACME", run_id=run_id, generation=claim.run.generation)
    return store, run_id, lease


class G4R4Tests:
    def test_result_write_fault(self, tmp_path: Path) -> None:
        # Sample: Accept O417 once. Fail result storage. Check an open intent and no retry before
        # reconciliation.
        store, run_id, lease = _setup(tmp_path)
        accepted = {"n": 0}
        real_put = store.put_payload
        calls = {"put": 0}

        def flaky_put(*, tenant: str, data: bytes) -> str:
            calls["put"] += 1
            if calls["put"] >= 2:  # request succeeds, result storage stays unavailable
                raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "disk full")
            return real_put(tenant=tenant, data=data)

        store.put_payload = flaky_put  # type: ignore[method-assign]
        runner = EffectRunner(lease)

        def submit(key: str) -> EffectResult:
            accepted["n"] += 1
            return EffectResult({"order": "O417", "ok": True})

        with pytest.raises(AgencoveryError) as exc:
            runner.run_effect(
                step="O417",
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request={"order": "O417"},
                call=submit,
            )
        assert exc.value.code is ErrorCode.STORE_UNAVAILABLE
        assert accepted["n"] == 1
        effs = store.read_effects(run_id, tenant="T-ACME")
        assert len(effs) == 1 and effs[0].state is EffectState.INTENT

        # Attempting again while open must refuse with EFFECT_OUTCOME_UNKNOWN and zero extra sends.
        with pytest.raises(AgencoveryError) as exc2:
            runner.run_effect(
                step="O417",
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request={"order": "O417"},
                call=submit,
            )
        assert exc2.value.code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert accepted["n"] == 1

    def test_receipt_commit_unknown(self, tmp_path: Path) -> None:
        # Sample: Commit a receipt and lose its acknowledgement. Reopen the store. Check the
        # original result and one provider call.
        store, run_id, lease = _setup(tmp_path)
        accepted = {"n": 0}
        real_write_receipt = store.write_receipt
        once = {"lost": False}

        def lose_ack(*args: Any, **kwargs: Any) -> Any:
            if not once["lost"]:
                once["lost"] = True
                real_write_receipt(*args, **kwargs)
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "ack lost after commit")

        store.write_receipt = lose_ack  # type: ignore[method-assign]
        runner = EffectRunner(lease)

        def submit(key: str) -> EffectResult:
            accepted["n"] += 1
            return EffectResult({"order": "O417", "status": "accepted"})

        rec = runner.run_effect(
            step="O417",
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            request={"order": "O417"},
            call=submit,
        )
        assert rec.memo_hit is True
        assert rec.result == {"order": "O417", "status": "accepted"}
        assert accepted["n"] == 1
        view = assess_effect(
            store.get_run(run_id, tenant="T-ACME"),
            store.read_effects(run_id, tenant="T-ACME")[0],
        )
        assert view.outcome is RecoveryOutcome.SUCCEEDED

    def test_probe_inconclusive(self, tmp_path: Path) -> None:
        # Sample: Return an inconclusive probe for O417. Check NEEDS_REVIEW and one original
        # submission.
        store, run_id, lease = _setup(tmp_path)
        runner = EffectRunner(lease)
        with pytest.raises(TimeoutError):
            runner.run_effect(
                step="O417",
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request={"order": "O417"},
                call=lambda k: (_ for _ in ()).throw(TimeoutError("network")),
            )

        class InconclusiveProbe:
            def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
                return ProbeResult(ProbeStatus.UNKNOWN, {})

        events = store.read_events(run_id, tenant="T-ACME")
        view = fold(run_id, events, FoldView(run_id))
        outcome = resolve_open_intents(
            lease,
            view,
            UnknownPolicy(require_definitive_not_found=True),
            InconclusiveProbe(),
        )
        assert outcome.review_code is ErrorCode.EFFECT_OUTCOME_UNKNOWN
        assert store.get_run(run_id, tenant="T-ACME").state is RunState.NEEDS_REVIEW

    def test_late_redaction_failure(self, tmp_path: Path) -> None:
        # Sample: Reject the response during sanitization after acceptance. Check no raw result and
        # no automatic unsafe repeat.
        store, run_id, lease = _setup(tmp_path)
        accepted = {"n": 0}
        policy = PayloadPolicy(redactor=RuleRedactor(known=frozenset({"CANARY17"})))
        runner = EffectRunner(lease, payload_policy=policy)

        def submit(key: str) -> EffectResult:
            accepted["n"] += 1
            # Return an unclassifiable object so late sanitization raises REDACTION_FAILED.
            return EffectResult({"order": "O417", "bad": object()})

        with pytest.raises(AgencoveryError) as exc:
            runner.run_effect(
                step="O417",
                safety_class=EffectClass.EXTERNAL_UNSAFE,
                request={"order": "O417", "secret": "CANARY17"},
                call=submit,
            )
        assert exc.value.code is ErrorCode.REDACTION_FAILED
        assert accepted["n"] == 1
        effs = store.read_effects(run_id, tenant="T-ACME")
        assert len(effs) == 1 and effs[0].state is EffectState.INTENT
        # Verify raw secret CANARY17 was never persisted in request payload.
        for (_, _), raw in store._payloads.items():
            if raw is not None:
                assert b"CANARY17" not in raw
