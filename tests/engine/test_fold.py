from dataclasses import replace

import pytest
from engine_support import TENANT, Env, make_env

from agencovery.engine.fold import check_chain, fold
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, digest_of


def booked_env() -> Env:
    # Sample: Run B-77. Book lot 1 with a receipt. Open an intent for lot 2. Return the env.
    env = make_env()
    env.claim()
    first = env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT)
    env.receipt(first, {"booking": "B-77", "shares": 100})
    env.intent("lot-2", EffectClass.EXTERNAL_IDEMPOTENT)
    return env


class TestFold:
    def test_fold_is_pure_and_repeatable(self) -> None:
        # Sample: Fold 4 events of B-77 two times. Get equal views. The event list stays equal.
        env = booked_env()
        events = env.store.read_events(env.run_id, tenant=TENANT)
        before = list(events)
        assert fold(env.run_id, events) == fold(env.run_id, events)
        assert events == before

    def test_incremental_fold_equals_full_fold(self) -> None:
        # Sample: Fold events 1 to 3, then 4 to 5 with that base. Get the view of one fold.
        env = booked_env()
        events = env.store.read_events(env.run_id, tenant=TENANT)
        part = fold(env.run_id, events[:3])
        assert fold(env.run_id, events[3:], part) == fold(env.run_id, events)

    def test_fold_reports_open_intent_and_memo(self) -> None:
        # Sample: Lot 1 has a receipt. Lot 2 has none. Get 1 open intent and 1 memo entry.
        env = booked_env()
        view = fold(env.run_id, env.store.read_events(env.run_id, tenant=TENANT))
        assert [e.key for e in view.open_intents] == [env.key("lot-2")]
        assert list(view.memo) == [env.key("lot-1")]
        assert view.memo[env.key("lot-1")].result_digest == digest_of(
            {"booking": "B-77", "shares": 100}
        )

    def test_fold_from_checkpoint_equals_full_fold(self) -> None:
        # Sample: Checkpoint after lot 1. Fold from the checkpoint event. Equal to the full fold.
        env = make_env()
        env.claim()
        env.receipt(env.intent("lot-1", EffectClass.PURE_READ))
        payload = env.store.put_payload(tenant=TENANT, data=b'{"turn":1}')
        record = env.store.checkpoint(
            env.run_id,
            env.generation,
            tenant=TENANT,
            state_digest=payload,
            state_payload_digest=payload,
            blob_digest=None,
            workspace_digest=None,
            pins_digest=digest_of({"model": "m-1"}),
        )
        env.intent("lot-2", EffectClass.PURE_READ, start=record.seq)
        events = env.store.read_events(env.run_id, tenant=TENANT)
        tail = env.store.read_events(env.run_id, tenant=TENANT, after_seq=record.seq - 1)
        full = fold(env.run_id, events)
        assert full.segment_start_seq == record.seq
        assert full.checkpoint == record
        assert len(full.effects) == 1
        assert (
            fold(env.run_id, tail, replace(full, last_seq=record.seq - 1)).effects == full.effects
        )

    def test_fold_refuses_gap_in_sequence(self) -> None:
        # Sample: Fold events 1, 2, 4. Raise CHAIN_BROKEN at seq 4.
        env = booked_env()
        events = env.store.read_events(env.run_id, tenant=TENANT)
        with pytest.raises(AgencoveryError) as caught:
            fold(env.run_id, [events[0], events[1], events[3]])
        assert caught.value.code == ErrorCode.CHAIN_BROKEN


class TestChain:
    def test_chain_check_detects_changed_event(self) -> None:
        # Sample: Change the reserve of lot 2 from 0 to 5. Raise CHAIN_BROKEN at that seq.
        env = booked_env()
        events = env.store.read_events(env.run_id, tenant=TENANT)
        bad = replace(events[-1], body={**events[-1].body, "reserve_micro_usd": 5})
        with pytest.raises(AgencoveryError) as caught:
            check_chain(env.run_id, [*events[:-1], bad])
        assert caught.value.code == ErrorCode.CHAIN_BROKEN
        assert caught.value.detail == f"seq {bad.seq}"

    def test_chain_check_accepts_a_segment_with_no_first_event(self) -> None:
        # Sample: Check events 3 to 5 of B-77 with no event 2. Pass.
        env = booked_env()
        events = env.store.read_events(env.run_id, tenant=TENANT)
        check_chain(env.run_id, events[2:])
        check_chain(env.run_id, events)

    def test_chain_check_detects_wrong_link(self) -> None:
        # Sample: Swap event 3 and 4 digests order. Raise CHAIN_BROKEN.
        env = booked_env()
        events = env.store.read_events(env.run_id, tenant=TENANT)
        bad = replace(events[3], prev_digest=events[1].digest)
        with pytest.raises(AgencoveryError) as caught:
            check_chain(env.run_id, [*events[:3], bad])
        assert caught.value.code == ErrorCode.CHAIN_BROKEN
