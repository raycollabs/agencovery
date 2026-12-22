from datetime import timedelta
from pathlib import Path

import pytest
from engine_support import REV, TENANT, Env, make_env
from fakes import FakeBlobs, FakeSnapshotter

from agencovery.engine.checkpoint import Checkpointer
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.recovery import recover
from agencovery.engine.sweep import BlobEntry, sweep
from agencovery.model import (
    AgencoveryError,
    EffectClass,
    ErrorCode,
    RunState,
)


def runs_of(env: Env) -> list[tuple[str, str]]:
    return [(TENANT, env.run_id)]


class TestSweepRuns:
    def test_expired_run_goes_to_pending_and_next_claim_resumes_it(self) -> None:
        # Sample: W1 dies. The sweep moves R-TRADE-0042 to PENDING. W2 claims. resume_count is 1.
        env = make_env()
        env.claim("W1")
        env.clock.advance(31)
        report = sweep(env.store, now=env.clock(), global_maintenance=True)
        assert report.expired_runs == [env.run_id]
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.wait_code) == (RunState.PENDING, ErrorCode.LEASE_EXPIRED)
        found = recover(env.store, tenant=TENANT, worker="W2", code_revisions=[REV])
        assert found is not None and found.running and found.run.resume_count == 1

    def test_repeat_of_sweep_changes_nothing(self) -> None:
        # Sample: Sweep two times. The second sweep returns no run. The log has the same events.
        env = make_env()
        env.claim("W1")
        env.clock.advance(31)
        sweep(env.store, now=env.clock(), global_maintenance=True)
        count = len(env.store.read_events(env.run_id, tenant=TENANT))
        again = sweep(env.store, now=env.clock(), global_maintenance=True)
        assert again.expired_runs == []
        assert len(env.store.read_events(env.run_id, tenant=TENANT)) == count

    def test_recovery_off_ends_lost(self) -> None:
        # Sample: Recovery is off. The lease ends. The sweep ends the run LOST with RECOVERY_OFF.
        env = make_env(recovery=False)
        env.claim("W1")
        env.clock.advance(31)
        sweep(env.store, now=env.clock(), global_maintenance=True)
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.end_code) == (RunState.LOST, ErrorCode.RECOVERY_OFF)

    def test_run_at_resume_limit_ends_failed(self) -> None:
        # Sample: max_resumes 0. The lease ends. The sweep ends the run FAILED with RESUME_LIMIT.
        env = make_env(max_resumes=0)
        env.claim("W1")
        env.clock.advance(31)
        sweep(env.store, now=env.clock(), global_maintenance=True)
        run = env.store.get_run(env.run_id, tenant=TENANT)
        assert (run.state, run.end_code) == (RunState.FAILED, ErrorCode.RESUME_LIMIT)

    def test_cancelled_run_with_expired_lease_ends_cancelled(self) -> None:
        # Sample: U-ANA cancels. W1 dies. The sweep ends the run CANCELLED.
        env = make_env()
        env.claim("W1")
        env.store.request_cancel(env.run_id, tenant=TENANT, actor="U-ANA")
        env.clock.advance(31)
        sweep(env.store, now=env.clock(), global_maintenance=True)
        assert env.state() == RunState.CANCELLED.value

    def test_live_lease_is_not_swept(self) -> None:
        # Sample: W1 beats at 20 s. At 31 s the lease is live. The sweep returns no run.
        env = make_env()
        env.claim("W1")
        env.clock.advance(20)
        LeaseKeeper(env.store, tenant=TENANT, run_id=env.run_id, generation=1).heartbeat_once()
        env.clock.advance(11)
        assert sweep(env.store, now=env.clock(), global_maintenance=True).expired_runs == []
        assert env.state() == RunState.RUNNING.value


class TestSweepBlobs:
    def make(self, work: Path) -> tuple[Env, FakeBlobs, str, str]:
        # Sample: C1 holds blob B1. A second blob B2 has no checkpoint. Return both digests.
        env = make_env()
        env.claim()
        (work / "booking.md").write_text("B-77")
        blobs = FakeBlobs()
        lease = LeaseKeeper(env.store, tenant=TENANT, run_id=env.run_id, generation=1)
        record = Checkpointer(EffectRunner(lease), FakeSnapshotter(blobs), work).take({"turn": 1})
        assert record.blob_digest is not None
        return env, blobs, record.blob_digest, blobs.put(b"orphan tar of C2")

    def test_orphan_blob_deleted_after_grace_with_audit(self, work: Path) -> None:
        # Sample: Blob B2 is 2 hours old with no checkpoint. Delete it. B1 stays. Audit row exists.
        env, blobs, used, orphan = self.make(work)
        old = env.clock() - timedelta(hours=2)
        report = sweep(
            env.store,
            now=env.clock(),
            global_maintenance=True,
            runs=runs_of(env),
            blobs=blobs,
            candidates=[BlobEntry(used, old), BlobEntry(orphan, old)],
            complete=True,
        )
        assert report.deleted_blobs == [orphan] and report.kept_blobs == 1
        assert not blobs.exists(orphan) and blobs.exists(used)
        assert blobs.audit == [(orphan, "agencovery-sweep", "orphan blob: no checkpoint reference")]

    def test_young_orphan_blob_is_kept(self, work: Path) -> None:
        # Sample: Blob B2 is 5 minutes old. The grace time is 1 hour. Keep it.
        env, blobs, _used, orphan = self.make(work)
        young = env.clock() - timedelta(minutes=5)
        report = sweep(
            env.store,
            now=env.clock(),
            global_maintenance=True,
            runs=runs_of(env),
            blobs=blobs,
            candidates=[BlobEntry(orphan, young)],
            complete=True,
        )
        assert report.deleted_blobs == [] and blobs.exists(orphan)

    def test_repeat_of_blob_sweep_is_idempotent(self, work: Path) -> None:
        # Sample: Sweep blob B2 two times. The first run deletes it. The second lists it as missing.
        env, blobs, _, orphan = self.make(work)
        old = env.clock() - timedelta(hours=2)
        reports = [
            sweep(
                env.store,
                now=env.clock(),
                global_maintenance=True,
                runs=runs_of(env),
                blobs=blobs,
                candidates=[BlobEntry(orphan, old)],
                complete=True,
            )
            for _ in range(2)
        ]
        assert [r.deleted_blobs for r in reports] == [[orphan], []]
        assert [r.missing_blobs for r in reports] == [[], [orphan]]
        assert len(blobs.audit) == 1

    def test_partial_run_list_deletes_no_blob(self, work: Path) -> None:
        # Sample: Run list omits the run of checkpoint C1. Complete is False. The blob of C1 stays.
        env, blobs, used, orphan = self.make(work)
        old = env.clock() - timedelta(hours=2)
        report = sweep(
            env.store,
            now=env.clock(),
            global_maintenance=True,
            runs=[],
            blobs=blobs,
            candidates=[BlobEntry(used, old), BlobEntry(orphan, old)],
        )
        assert report.deleted_blobs == [] and report.kept_blobs == 2
        assert blobs.exists(used) and blobs.exists(orphan) and blobs.audit == []

    def test_candidates_without_run_list_are_refused(self, work: Path) -> None:
        # Sample: Give blob candidates and no run list. Raise BAD_ARGUMENT. Delete nothing.
        env, blobs, used, _ = self.make(work)
        old = env.clock() - timedelta(hours=2)
        with pytest.raises(AgencoveryError) as caught:
            sweep(
                env.store,
                now=env.clock(),
                global_maintenance=True,
                blobs=blobs,
                candidates=[BlobEntry(used, old)],
            )
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
        assert blobs.exists(used) and blobs.audit == []


class TestSweepProjection:
    def test_clean_projection_across_segments_has_no_mismatch(self, work: Path) -> None:
        # Sample: Lot 1 before C1 and lot 2 after C1. Fold and rows agree. Get an empty list.
        env = make_env()
        env.claim()
        lease = LeaseKeeper(env.store, tenant=TENANT, run_id=env.run_id, generation=1)
        runner = EffectRunner(lease)
        for step in ("lot-1", "lot-2"):
            runner.run_effect(
                step=step,
                safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
                request={"lot": step},
                call=lambda k: EffectResult({"ok": 1}, 0),
            )
            Checkpointer(runner).take({"after": step})
        assert (
            sweep(
                env.store, now=env.clock(), global_maintenance=True, runs=runs_of(env)
            ).projection_mismatches
            == []
        )

    def test_changed_effect_row_is_reported(self) -> None:
        # Sample: A test changes the charge of lot 1 to 7. The sweep reports the field.
        env = make_env()
        env.claim()
        key = env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
        env.receipt(key)
        env.store.change_effect(env.run_id, key, 1, charged_micro_usd=7)  # type: ignore[attr-defined]
        report = sweep(env.store, now=env.clock(), global_maintenance=True, runs=runs_of(env))
        assert report.projection_mismatches == [f"{env.run_id}:{key}:1:charged_micro_usd"]

    def test_open_intent_in_ended_run_is_reported(self) -> None:
        # Sample: W1 opens lot 1 and the run ends FAILED. The report lists the run with 1 intent.
        env = make_env()
        env.claim()
        env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT, reserve=40_000)
        env.store.end(
            env.run_id, 1, tenant=TENANT, state=RunState.FAILED, code=ErrorCode.WORKER_ERROR
        )
        report = sweep(env.store, now=env.clock(), global_maintenance=True, runs=runs_of(env))
        assert report.open_intents_in_ended_runs == [(env.run_id, 1)]
        assert report.projection_mismatches == []
