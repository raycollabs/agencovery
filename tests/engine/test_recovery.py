from pathlib import Path
from typing import Any

import pytest
from engine_support import REV, TENANT, Env, make_env
from fakes import FakeBlobs, FakeSnapshotter

from agencovery.engine.effects import EffectResult
from agencovery.engine.recovery import RecoveryResult, recover
from agencovery.engine.unknown import UnknownPolicy, resolve_review
from agencovery.model import (
    AgencoveryError,
    Decision,
    EffectClass,
    ErrorCode,
    EventKind,
    RunState,
    digest_of,
)


def checkpoint(env: Env, snap: FakeSnapshotter, folder: Path, turn: int = 1) -> Any:
    # Sample: Save the folder with booking.md. Checkpoint the state {"turn": 1}. Get record C1.
    blob, ws = snap.save(folder)
    payload = env.store.put_payload(tenant=TENANT, data=b'{"turn":%d}' % turn)
    return env.store.checkpoint(
        env.run_id,
        env.generation,
        tenant=TENANT,
        state_digest=payload,
        state_payload_digest=payload,
        blob_digest=blob,
        workspace_digest=ws,
        pins_digest=digest_of({"model": "m-1"}),
    )


def recover_as(env: Env, snap: FakeSnapshotter | None, folder: Path, **kw: Any) -> Any:
    env.clock.advance(31)
    return recover(
        env.store,
        tenant=TENANT,
        worker="W2",
        code_revisions=[REV],
        workspace=folder,
        snapshotter=snap,
        **kw,
    )


def setup(work: Path) -> tuple[Env, FakeSnapshotter, Path, Path]:
    env = make_env()
    env.claim("W1")
    snap = FakeSnapshotter(FakeBlobs())
    old, new = work / "w1", work / "w2"
    old.mkdir()
    new.mkdir()
    (old / "booking.md").write_text("B-77: lot 1 of 100 shares")
    return env, snap, old, new


class TestRecovery:
    def test_first_claim_starts_fresh(self) -> None:
        # Sample: Claim B-77 for the first time. State RUNNING. No restore. No RESUMED event.
        env = make_env()
        found = recover(env.store, tenant=TENANT, worker="W1", code_revisions=[REV])
        assert found is not None and found.running and not found.restored
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert EventKind.RESUMED not in kinds

    def test_claim_of_other_code_revision_gives_none(self) -> None:
        # Sample: Run needs rev-a1. A worker of rev-b2 claims. Get None.
        env = make_env()
        assert recover(env.store, tenant=TENANT, worker="W1", code_revisions=["rev-b2"]) is None

    def test_crash_between_checkpoints_resumes_with_recorded_results(self, work: Path) -> None:
        # Sample: W1 books lot 1, checkpoints, books lot 2, dies. W2 reruns both. One booking each.
        env, snap, old, new = setup(work)
        from agencovery.engine.effects import EffectRunner
        from agencovery.engine.fold import FoldView
        from agencovery.engine.lease import LeaseKeeper

        lease = LeaseKeeper(env.store, tenant=TENANT, run_id=env.run_id, generation=1)
        runner = EffectRunner(lease, FoldView(env.run_id))
        broker: list[str] = []

        def book(runner: Any, lot: int) -> Any:
            return runner.run_effect(
                step=f"lot-{lot}",
                safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
                request={"order": "B-77", "lot": lot, "shares": 100},
                call=lambda k: broker.append(k) or EffectResult({"lot": lot}),
            )

        book(runner, 1)
        cp = checkpoint(env, snap, old)
        runner.start_segment(cp.seq)
        book(runner, 2)
        found = recover_as(env, snap, new)
        assert isinstance(found, RecoveryResult) and found.running and found.restored
        assert found.state_payload == b'{"turn":1}'
        assert (new / "booking.md").read_text() == "B-77: lot 1 of 100 shares"
        assert found.runner is not None
        again = book(found.runner, 2)
        assert again.memo_hit and len(broker) == 2
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds.count(EventKind.RESTORED) == 1 and kinds.count(EventKind.RESUMED) == 1

    def test_local_write_runs_again_on_restored_workspace(self, work: Path) -> None:
        # Sample: Crash during the write of booking.md. Restore C1. Write the file again. Same text.
        env, snap, old, new = setup(work)
        checkpoint(env, snap, old)
        env.intent("write-1", EffectClass.LOCAL_WRITE, request={"file": "booking.md"})
        (old / "booking.md").write_text("half written")
        found = recover_as(env, snap, new)
        assert found.running and (new / "booking.md").read_text() == "B-77: lot 1 of 100 shares"

        def rewrite(key: str) -> EffectResult:
            (new / "booking.md").write_text("B-77: lots 1 and 2")
            return EffectResult({})

        found.runner.run_effect(
            step="write-1",
            safety_class=EffectClass.LOCAL_WRITE,
            request={"file": "booking.md"},
            call=rewrite,
        )
        assert (new / "booking.md").read_text() == "B-77: lots 1 and 2"

    def test_resume_limit_ends_failed(self) -> None:
        # Sample: max_resumes 2. Lose the worker 3 times. The next claim ends FAILED RESUME_LIMIT.
        env = make_env(max_resumes=2)
        recover(env.store, tenant=TENANT, worker="W1", code_revisions=[REV])
        for n in (2, 3):
            env.clock.advance(31)
            got = recover(env.store, tenant=TENANT, worker=f"W{n}", code_revisions=[REV])
            assert got is not None and got.running
        env.clock.advance(31)
        assert recover(env.store, tenant=TENANT, worker="W4", code_revisions=[REV]) is None
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.end_code) == (RunState.FAILED, ErrorCode.RESUME_LIMIT)

    def test_recovery_off_is_not_claimed(self) -> None:
        # Sample: Recovery is off. The lease ends. W2 claims. Get None. The run stays unclaimed.
        env = make_env(recovery=False)
        env.claim("W1")
        env.clock.advance(31)
        assert recover(env.store, tenant=TENANT, worker="W2", code_revisions=[REV]) is None
        assert env.state() == RunState.RUNNING.value

    def test_cancel_requested_run_ends_cancelled(self) -> None:
        # Sample: U-ANA cancels. The run waits for review. O-7 continues. W2 claims. CANCELLED.
        env = make_env()
        env.claim("W1")
        key = env.intent("email-1", EffectClass.EXTERNAL_UNSAFE)
        env.store.request_cancel(env.run_id, tenant=TENANT, actor="U-ANA")
        env.store.mark_review(
            env.run_id, 1, tenant=TENANT, effect_key=key, code=ErrorCode.EFFECT_OUTCOME_UNKNOWN
        )
        resolve_review(
            env.store,
            tenant=TENANT,
            run_id=env.run_id,
            effect_key=key,
            decision=Decision.CONTINUE,
            actor="O-7",
        )
        found = recover_as(env, None, Path("."))
        assert found is not None and found.run.state == RunState.CANCELLED

    @pytest.mark.parametrize(
        ("fail", "state", "code"),
        [
            (ErrorCode.BLOB_NOT_FOUND, RunState.LOST, ErrorCode.SNAPSHOT_MISSING),
            (ErrorCode.SNAPSHOT_MISSING, RunState.LOST, ErrorCode.SNAPSHOT_MISSING),
            (ErrorCode.RESTORE_DIGEST_MISMATCH, RunState.FAILED, ErrorCode.RESTORE_DIGEST_MISMATCH),
            (ErrorCode.SNAPSHOT_PATH_INVALID, RunState.FAILED, ErrorCode.SNAPSHOT_PATH_INVALID),
        ],
    )
    def test_restore_failures_end_in_explicit_state(
        self, work: Path, fail: ErrorCode, state: RunState, code: ErrorCode
    ) -> None:
        # Sample: Restore C1 raises BLOB_NOT_FOUND. End LOST with SNAPSHOT_MISSING. No fallback.
        env, snap, old, new = setup(work)
        checkpoint(env, snap, old)
        snap.fail_with = fail
        found = recover_as(env, snap, new)
        assert found.run.state == state and found.run.end_code == code
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert EventKind.RESTORE_FAILED in kinds and EventKind.RESUMED not in kinds

    def test_workspace_digest_mismatch_ends_failed(self, work: Path) -> None:
        # Sample: Restore C1 gives a changed workspace digest. End FAILED RESTORE_DIGEST_MISMATCH.
        env, snap, old, new = setup(work)
        checkpoint(env, snap, old)
        snap.wrong_digest = True
        found = recover_as(env, snap, new)
        assert found.run.end_code == ErrorCode.RESTORE_DIGEST_MISMATCH

    def test_purged_state_payload_ends_lost(self, work: Path) -> None:
        # Sample: The state payload of C1 is gone. End LOST SNAPSHOT_MISSING.
        env, snap, old, new = setup(work)
        checkpoint(env, snap, old)
        env.store.clear_payloads()  # type: ignore[attr-defined]
        found = recover_as(env, snap, new)
        assert (found.run.state, found.run.end_code) == (RunState.LOST, ErrorCode.SNAPSHOT_MISSING)

    def test_changed_event_ends_failed_chain_broken(self) -> None:
        # Sample: Change the reserve of lot 1 in the log. W2 claims. End FAILED CHAIN_BROKEN.
        env = make_env()
        env.claim("W1")
        env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        last = env.store.read_events(env.run_id, tenant=TENANT)[-1]
        env.store.change_event_body(  # type: ignore[attr-defined]
            env.run_id, last.seq, {**last.body, "reserve_micro_usd": 9}
        )
        found = recover_as(env, None, Path("."))
        assert (found.run.state, found.run.end_code) == (RunState.FAILED, ErrorCode.CHAIN_BROKEN)

    def test_open_intent_unresolved_gives_needs_review(self, work: Path) -> None:
        # Sample: Crash in the email E-9. No probe. W2 recovers. State NEEDS_REVIEW. No RESUMED.
        env, snap, _, new = setup(work)
        env.intent("email-1", EffectClass.EXTERNAL_UNSAFE)
        found = recover_as(env, snap, new)
        assert found.run.state == RunState.NEEDS_REVIEW and found.runner is None
        assert found.run.wait_code == ErrorCode.EFFECT_OUTCOME_UNKNOWN

    def test_open_intent_resolved_by_rule_resumes(self, work: Path) -> None:
        # Sample: Crash in the model call of 40000. W2 counts it held and resumes in RUNNING.
        env, snap, _, new = setup(work)
        env.intent("turn-1", EffectClass.MODEL_CALL, reserve=40_000)
        found = recover_as(env, snap, new, policy=UnknownPolicy())
        assert found.running and found.run.reserved_micro_usd == 40_000

    def test_every_crashed_run_ends_in_explicit_state(self) -> None:
        # Sample: Crash a run 5 times with max_resumes 3. It ends. No run stays RUNNING for ever.
        env = make_env(max_resumes=3)
        for n in range(1, 6):
            env.clock.advance(31)
            recover(env.store, tenant=TENANT, worker=f"W{n}", code_revisions=[REV])
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert run.state == RunState.FAILED and run.end_code == ErrorCode.RESUME_LIMIT

    def test_stale_worker_cannot_continue_after_recovery(self) -> None:
        # Sample: W1 is fenced after W2 recovers. W1 writes an intent. Raise STALE_GENERATION.
        env = make_env()
        env.claim("W1")
        recover_as(env, None, Path("."))
        with pytest.raises(AgencoveryError) as caught:
            env.intent("lot-9", EffectClass.PURE_READ)
        assert caught.value.code == ErrorCode.STALE_GENERATION
