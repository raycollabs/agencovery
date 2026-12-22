from pathlib import Path

import pytest
from engine_support import REV, TENANT, Env, Flaky, make_env
from fakes import FakeBlobs, FakeSnapshotter

from agencovery.engine.checkpoint import Checkpointer, CheckpointPolicy
from agencovery.engine.effects import EffectResult, EffectRunner
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, EventKind, digest_of


def build(
    work: Path, policy: CheckpointPolicy | None = None, store: object | None = None
) -> tuple[Env, EffectRunner, Checkpointer, FakeSnapshotter]:
    # Sample: Claim B-77. Make folder with booking.md. Make a runner and a checkpointer for it.
    env = make_env()
    env.claim()
    (work / "booking.md").write_text("B-77: lot 1 of 100 shares")
    lease = LeaseKeeper(
        store or env.store,  # type: ignore[arg-type]
        tenant=TENANT,
        run_id=env.run_id,
        generation=env.generation,
        sleep=lambda _s: None,
    )
    runner = EffectRunner(lease)
    snap = FakeSnapshotter(FakeBlobs())
    return env, runner, Checkpointer(runner, snap, work, policy), snap


def effect(runner: EffectRunner, step: str, cls: EffectClass, cp: Checkpointer) -> None:
    runner.run_effect(
        step=step, safety_class=cls, request={"step": step}, call=lambda k: EffectResult({"ok": 1})
    )
    cp.note(cls)


class TestCheckpoint:
    def test_checkpoint_refused_with_open_intent_and_no_blob(self, work: Path) -> None:
        # Sample: Intent for lot 2 has no receipt. Checkpoint raises OPEN_INTENT. No blob is saved.
        env, _, cp, snap = build(work)
        env.intent("lot-2", EffectClass.EXTERNAL_IDEMPOTENT)
        with pytest.raises(AgencoveryError) as caught:
            cp.take({"turn": 2})
        assert caught.value.code == ErrorCode.OPEN_INTENT
        assert snap.saved == 0 and snap.blobs.data == {}

    def test_checkpoint_records_state_blob_and_pins(self, work: Path) -> None:
        # Sample: Checkpoint {"turn": 2}. The record holds the state digest, blob and pins digest.
        env, runner, cp, snap = build(work)
        effect(runner, "lot-1", EffectClass.EXTERNAL_IDEMPOTENT, cp)
        record = cp.take({"turn": 2})
        assert record.state_digest == digest_of({"turn": 2})
        assert record.pins_digest == digest_of({"model": "m-1"})
        assert record.blob_digest in snap.blobs.data
        data = env.store.get_payload(record.state_payload_digest, tenant=TENANT)
        assert data == b'{"turn":2}'
        assert runner.segment_start == record.seq

    def test_new_segment_gives_new_keys(self, work: Path) -> None:
        # Sample: Step "lot-1" before C1 and after C1 give two keys.
        _, runner, cp, _ = build(work)
        before = runner.key_for("lot-1")
        record = cp.take({"turn": 1})
        assert runner.key_for("lot-1") != before and runner.segment_start == record.seq

    def test_snapshot_only_after_a_local_write(self, work: Path) -> None:
        # Sample: C1 saves a blob. A booking follows. C2 saves none. A file write follows. C3 saves.
        _, runner, cp, snap = build(work)
        first = cp.take({"turn": 1})
        effect(runner, "lot-1", EffectClass.EXTERNAL_IDEMPOTENT, cp)
        second = cp.take({"turn": 2})
        assert snap.saved == 1 and second.blob_digest == first.blob_digest
        (work / "booking.md").write_text("B-77: lots 1 and 2")
        effect(runner, "write-1", EffectClass.LOCAL_WRITE, cp)
        third = cp.take({"turn": 3})
        assert snap.saved == 2 and third.blob_digest != second.blob_digest

    def test_repeat_of_checkpoint_is_idempotent(self, work: Path) -> None:
        # Sample: Checkpoint {"turn": 1} two times with no event between. One CHECKPOINT event.
        env, _, cp, snap = build(work)
        one, two = cp.take({"turn": 1}), cp.take({"turn": 1})
        assert one == two and snap.saved == 1
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert kinds.count(EventKind.CHECKPOINT) == 1

    def test_policy_after_external_write_and_after_ten_effects(self, work: Path) -> None:
        # Sample: 9 reads are not due. The 10th read is due. A booking is due at once.
        _, runner, cp, _ = build(work)
        for n in range(9):
            effect(runner, f"read-{n}", EffectClass.PURE_READ, cp)
        assert not cp.due()
        effect(runner, "read-9", EffectClass.PURE_READ, cp)
        assert cp.due()
        cp.take({"turn": 1})
        assert not cp.due()
        effect(runner, "lot-1", EffectClass.EXTERNAL_IDEMPOTENT, cp)
        assert cp.due()

    def test_checkpoint_without_snapshotter_has_no_blob(self, work: Path) -> None:
        # Sample: A run with no folder. Checkpoint {"turn": 1}. The blob digest is None.
        _, runner, _, _ = build(work)
        record = Checkpointer(runner).take({"turn": 1})
        assert record.blob_digest is None and record.workspace_digest is None

    def test_stale_worker_checkpoint_is_refused(self, work: Path) -> None:
        # Sample: W2 claims after W1 lost the lease. W1 checkpoints. Raise STALE_GENERATION.
        env, _, cp, _ = build(work)
        env.clock.advance(31)
        env.store.claim(tenant=TENANT, worker="W2", code_revisions=[REV])
        with pytest.raises(AgencoveryError) as caught:
            cp.take({"turn": 1})
        assert caught.value.code == ErrorCode.STALE_GENERATION

    def test_crash_between_blob_and_row_leaves_orphan_blob(self, work: Path) -> None:
        # Sample: The store fails 3 times at the row. The blob exists. No CHECKPOINT event exists.
        env = make_env()
        env.claim()
        flaky = Flaky(env.store)
        flaky.fail["checkpoint"] = [ErrorCode.STORE_UNAVAILABLE] * 3
        (work / "booking.md").write_text("B-77")
        lease = LeaseKeeper(
            flaky,  # type: ignore[arg-type]
            tenant=TENANT,
            run_id=env.run_id,
            generation=env.generation,
            sleep=lambda _s: None,
        )
        snap = FakeSnapshotter(FakeBlobs())
        cp = Checkpointer(EffectRunner(lease), snap, work)
        with pytest.raises(AgencoveryError) as caught:
            cp.take({"turn": 1})
        assert caught.value.code == ErrorCode.STORE_UNAVAILABLE
        assert len(snap.blobs.data) == 1
        kinds = [e.kind for e in env.store.read_events(env.run_id, tenant=TENANT)]
        assert EventKind.CHECKPOINT not in kinds
