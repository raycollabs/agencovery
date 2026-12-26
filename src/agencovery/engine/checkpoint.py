from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agencovery.engine.effects import EffectRunner
from agencovery.model import (
    AgencoveryError,
    CheckpointRecord,
    EffectClass,
    EffectState,
    ErrorCode,
    EventKind,
    canonical_json,
    digest_of,
)
from agencovery.ports import Snapshotter

EXTERNAL_WRITES = frozenset(
    {EffectClass.EXTERNAL_IDEMPOTENT, EffectClass.EXTERNAL_UNSAFE, EffectClass.A2A_CALL}
)


@dataclass(frozen=True)
class CheckpointPolicy:
    every_effects: int = 10
    after_external_write: bool = True


class Checkpointer:
    def __init__(
        self,
        runner: EffectRunner,
        snapshotter: Snapshotter | None = None,
        workspace: Path | None = None,
        policy: CheckpointPolicy | None = None,
    ) -> None:
        # Sample: Policy 10 effects. After 3 reads and 1 booking of lot 1, due is True (booking).
        self.runner = runner
        self.snapshotter = snapshotter
        self.workspace = workspace
        self.policy = policy or CheckpointPolicy()
        self._count = 0
        self._external = False
        self._dirty = False

    def note(self, safety_class: EffectClass) -> None:
        # Sample: Note a LOCAL_WRITE of booking.md. The next checkpoint takes a new snapshot.
        self._count += 1
        self._external = self._external or safety_class in EXTERNAL_WRITES
        self._dirty = self._dirty or safety_class == EffectClass.LOCAL_WRITE

    def _since_checkpoint(self) -> tuple[int, bool, bool]:
        # Sample: After C1, lot 1 booking and a booking.md write have receipts. Get 2, True, True.
        lease, store = self.runner.lease, self.runner.store
        events = lease.call(
            store.read_events,
            lease.run_id,
            tenant=lease.tenant,
            after_seq=self.runner.segment_start,
        )
        classes: dict[tuple[str | None, int | None], EffectClass] = {}
        external, dirty, found = self._external, self._dirty, 0
        for event in events:
            slot = (event.effect_key, event.attempt)
            if event.kind == EventKind.EFFECT_INTENT:
                classes[slot] = EffectClass(event.body["safety_class"])
            elif event.kind == EventKind.EFFECT_RECEIPT and slot in classes:
                found += 1
                external = external or classes[slot] in EXTERNAL_WRITES
                dirty = dirty or classes[slot] == EffectClass.LOCAL_WRITE
        return max(self._count, found), external, dirty

    def due(self) -> bool:
        # Sample: 10 reads give True. 9 reads give False. One booking gives True.
        count, external, _ = self._since_checkpoint()
        if count >= self.policy.every_effects:
            return True
        return self.policy.after_external_write and external

    def take(self, state: dict[str, Any]) -> CheckpointRecord:
        # Sample: Checkpoint {"turn": 3} with an open intent for lot 2. Raise OPEN_INTENT. No blob.
        # Sample: Checkpoint {"turn": 3} two times with no event between. One record.
        # Sample: Step "pay" runs in another thread. Raise OPEN_INTENT. The segment stays.
        with self.runner.guard.pause():
            return self._take(state)

    def _take(self, state: dict[str, Any]) -> CheckpointRecord:
        lease, store = self.runner.lease, self.runner.store
        lease.check()
        records = lease.call(store.read_effects, lease.run_id, tenant=lease.tenant)
        if any(r.state == EffectState.INTENT for r in records):
            raise AgencoveryError(ErrorCode.OPEN_INTENT, lease.run_id)
        run = lease.call(store.get_run, lease.run_id, tenant=lease.tenant)
        latest = lease.call(store.latest_checkpoint, lease.run_id, tenant=lease.tenant)
        state_digest = digest_of(state)
        if latest and latest.seq == run.last_seq and latest.state_digest == state_digest:
            return latest
        payload = lease.call(store.put_payload, tenant=lease.tenant, data=canonical_json(state))
        blob = latest.blob_digest if latest else None
        workspace_digest = latest.workspace_digest if latest else None
        snapshotter, workspace = self.snapshotter, self.workspace
        dirty = self._since_checkpoint()[2]
        if snapshotter is not None and workspace is not None and (dirty or blob is None):
            blob, workspace_digest = snapshotter.save(workspace)
        record = lease.call(
            store.checkpoint,
            lease.run_id,
            lease.generation,
            tenant=lease.tenant,
            state_digest=state_digest,
            state_payload_digest=payload,
            blob_digest=blob,
            workspace_digest=workspace_digest,
            pins_digest=digest_of(run.pins),
        )
        self.runner.start_segment(record.seq)
        self._count, self._external, self._dirty = 0, False, False
        return record
