from engine_support import PRINCIPAL, TENANT, make_env

from agencovery.engine.fork import fork, read_lineage
from agencovery.engine.recovery import recover
from agencovery.model import EffectClass, EventKind, sha256_hex


class ForkTests:
    def test_fork_copies_log_and_new_run_diverges(self) -> None:
        # Sample: Book lot-1, checkpoint, book lot-2 on the parent. Fork at the checkpoint.
        # Sample: The lineage shows parent events 1 to cut, then 3 fork events.
        # Sample: The fork books lot-3. The parent log has no lot-3.
        env = make_env()
        env.claim()
        env.receipt(env.intent("lot-1", EffectClass.EXTERNAL_IDEMPOTENT))
        raw = b"lot-1 booked"
        digest = env.store.put_payload(tenant=TENANT, data=raw)
        record = env.store.checkpoint(
            env.run_id,
            env.generation,
            tenant=TENANT,
            state_digest=sha256_hex(raw),
            state_payload_digest=digest,
            blob_digest=None,
            workspace_digest=None,
            pins_digest=sha256_hex(b"pins"),
        )
        env.receipt(env.intent("lot-2", EffectClass.EXTERNAL_IDEMPOTENT))
        parent_len = len(env.store.read_events(env.run_id, tenant=TENANT))
        child = fork(
            env.store,
            env.run_id,
            tenant=TENANT,
            checkpoint_seq=record.seq,
            request_key="what-if-1",
            max_micro_usd=5000,
            actor="U-ANA",
            principal=PRINCIPAL,
            pin_overrides={"model": "m-2"},
        )
        lineage = read_lineage(env.store, child.run_id, tenant=TENANT)
        assert [e.seq for e in lineage.parent_events] == list(range(1, record.seq + 1))
        assert [e.kind for e in lineage.own_events] == [
            EventKind.RUN_CREATED.value,
            EventKind.CHECKPOINT.value,
            EventKind.PIN_CHANGED.value,
        ]
        env.store.end(env.run_id, env.generation, tenant=TENANT, state="SUCCEEDED", code=None)
        result = recover(env.store, tenant=TENANT, worker="W2", code_revisions=["rev-a1"])
        assert result is not None and result.run.run_id == child.run_id
        assert result.run.pins == {"model": "m-2"}
        key = env.key("lot-3")
        result.lease.store.write_intent(
            child.run_id,
            result.run.generation,
            tenant=TENANT,
            effect_key=key,
            attempt=1,
            safety_class=EffectClass.EXTERNAL_IDEMPOTENT,
            request_digest=sha256_hex(b"lot-3"),
            request_payload_digest=None,
            reserve_micro_usd=0,
        )
        assert len(env.store.read_events(env.run_id, tenant=TENANT)) == parent_len + 1
        assert all(e.effect_key != key for e in env.store.read_events(env.run_id, tenant=TENANT))
