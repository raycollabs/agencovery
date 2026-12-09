from pathlib import Path

import pytest
from engine_support import TENANT, Env
from fakes import FakeBlobs
from test_checkpoint import build, effect

from agencovery.engine.compact import compact_segment, open_slots, verify_archives
from agencovery.engine.fold import fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, EventKind


def booked(work: Path) -> tuple[Env, LeaseKeeper, FakeBlobs, int]:
    # Sample: Book lot-1 and lot-2, then take a checkpoint. Events 1 to 8 end at the checkpoint.
    env, runner, cp, _ = build(work)
    effect(runner, "lot-1", EffectClass.EXTERNAL_IDEMPOTENT, cp)
    effect(runner, "lot-2", EffectClass.EXTERNAL_IDEMPOTENT, cp)
    record = cp.take({"turn": 2})
    return env, runner.lease, FakeBlobs(), record.seq


class TestCompaction:
    def test_compaction_keeps_fold_and_source_link(self, work: Path) -> None:
        # Sample: Compact events 1 to the checkpoint. The fold is equal. The link holds the archive.
        env, lease, blobs, last = booked(work)
        before = fold(env.run_id, env.store.read_events(env.run_id, tenant=TENANT))
        link = compact_segment(lease, blobs, first_seq=1, last_seq=last)
        events = env.store.read_events(env.run_id, tenant=TENANT)
        after = fold(env.run_id, events)
        assert events[-1].kind == EventKind.SEGMENT_COMPACTED.value
        assert events[-1].body["archive_digest"] == link.archive_digest
        assert blobs.exists(link.archive_digest)
        assert after.effects == before.effects
        assert verify_archives(env.store, blobs, env.run_id, tenant=TENANT) == 1

    def test_open_intent_is_found_and_stays_out_of_a_closed_segment(self, work: Path) -> None:
        # Sample: Intent for lot-3 has no receipt. open_slots lists lot-3. Segment 1 has none.
        env, runner, cp, _ = build(work)
        effect(runner, "lot-1", EffectClass.EXTERNAL_IDEMPOTENT, cp)
        record = cp.take({"turn": 1})
        env.intent("lot-3", EffectClass.EXTERNAL_IDEMPOTENT, start=record.seq)
        events = env.store.read_events(env.run_id, tenant=TENANT)
        assert open_slots(events, events) == [env.key("lot-3", record.seq)]
        assert open_slots(events[: record.seq], events) == []
        link = compact_segment(runner.lease, FakeBlobs(), first_seq=1, last_seq=record.seq)
        assert link.event_count == record.seq

    def test_compacted_log_passes_verify_chain(self, work: Path) -> None:
        # Sample: Compact segment 1. The store chain check passes. A changed archive byte fails.
        env, lease, blobs, last = booked(work)
        link = compact_segment(lease, blobs, first_seq=1, last_seq=last)
        env.store.verify_chain(env.run_id, tenant=TENANT)
        blobs.data[link.archive_digest] = blobs.data[link.archive_digest].replace(
            b"EFFECT_INTENT", b"EFFECT_INTENX", 1
        )
        with pytest.raises(AgencoveryError) as caught:
            verify_archives(env.store, blobs, env.run_id, tenant=TENANT)
        assert caught.value.code == ErrorCode.ARCHIVE_DIGEST_MISMATCH

    def test_effect_key_survives_compaction(self, work: Path) -> None:
        # Sample: Book lot-1 and lot-2. Compact. The link lists both effect keys.
        env, lease, blobs, last = booked(work)
        link = compact_segment(lease, blobs, first_seq=1, last_seq=last)
        assert set(link.effect_keys) == {env.key("lot-1"), env.key("lot-2")}
        events = env.store.read_events(env.run_id, tenant=TENANT)
        assert set(events[-1].body["effect_keys"]) == set(link.effect_keys)

    def test_range_must_end_at_a_checkpoint_and_cannot_repeat(self, work: Path) -> None:
        # Sample: Range 1 to 3 ends at an intent: refused. Range 1 to checkpoint twice: refused.
        _, lease, blobs, last = booked(work)
        with pytest.raises(AgencoveryError) as first:
            compact_segment(lease, blobs, first_seq=1, last_seq=3)
        assert first.value.code == ErrorCode.BAD_ARGUMENT
        compact_segment(lease, blobs, first_seq=1, last_seq=last)
        with pytest.raises(AgencoveryError) as second:
            compact_segment(lease, blobs, first_seq=1, last_seq=last)
        assert second.value.code == ErrorCode.ALREADY_RECORDED
