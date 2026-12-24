from dataclasses import dataclass
from pathlib import Path

from agencovery.engine.admission import AdmissionHook, ClaimRequest, admit_claim
from agencovery.engine.effects import EffectRunner
from agencovery.engine.fold import FoldView, check_chain, fold
from agencovery.engine.lease import LeaseKeeper
from agencovery.engine.payload_policy import PayloadPolicy
from agencovery.engine.unknown import UnknownPolicy, resolve_open_intents
from agencovery.model import (
    AgencoveryError,
    ErrorCode,
    EventKind,
    RunState,
    RunView,
    require_tenant,
)
from agencovery.ports import Reconciler, RunStore, Snapshotter

MISSING_CODES = frozenset({ErrorCode.BLOB_NOT_FOUND, ErrorCode.SNAPSHOT_MISSING})
FAILED_RESTORE_CODES = frozenset(
    {ErrorCode.RESTORE_DIGEST_MISMATCH, ErrorCode.SNAPSHOT_PATH_INVALID}
)
PAYLOAD_MISSING_CODES = frozenset({ErrorCode.NOT_FOUND, ErrorCode.PAYLOAD_PURGED})


@dataclass(frozen=True)
class RecoveryResult:
    run: RunView
    lease: LeaseKeeper
    runner: EffectRunner | None
    state_payload: bytes | None
    restored: bool
    code: ErrorCode | None = None

    @property
    def running(self) -> bool:
        return self.run.state == RunState.RUNNING


def _stop(
    lease: LeaseKeeper, state: RunState, code: ErrorCode | None, detail: dict[str, object]
) -> RecoveryResult:
    # Sample: Digest mismatch at checkpoint seq 12. Write RESTORE_FAILED. End FAILED with the code.
    store = lease.store
    if code is not None and state in (RunState.FAILED, RunState.LOST):
        lease.call(
            store.append_engine_event,
            lease.run_id,
            lease.generation,
            tenant=lease.tenant,
            kind=EventKind.RESTORE_FAILED.value,
            body={"code": code.value, **detail},
        )
    lease.call(
        store.end, lease.run_id, lease.generation, tenant=lease.tenant, state=state, code=code
    )
    run = store.get_run(lease.run_id, tenant=lease.tenant)
    return RecoveryResult(run, lease, None, None, False, code)


def recover(
    store: RunStore,
    *,
    tenant: str,
    worker: str,
    code_revisions: list[str],
    workspace: Path | None = None,
    snapshotter: Snapshotter | None = None,
    policy: UnknownPolicy | None = None,
    payload_policy: PayloadPolicy | None = None,
    reconciler: Reconciler | None = None,
    lease_seconds: int = 30,
    admission: AdmissionHook | None = None,
) -> RecoveryResult | None:
    # Sample: W2 claims R-TRADE-0042 after W1 died. Restore checkpoint C1. State RUNNING. RESUMED.
    # Sample: The blob of C1 is gone. End LOST with SNAPSHOT_MISSING. Restore never tries C0.
    expected_tenant = require_tenant(tenant)
    admit_claim(
        admission, ClaimRequest(worker, tuple(code_revisions), lease_seconds, expected_tenant)
    )
    claim = store.claim(
        tenant=expected_tenant,
        worker=worker,
        code_revisions=code_revisions,
        lease_seconds=lease_seconds,
    )
    if claim is None:
        return None
    run = claim.run
    if run.tenant != expected_tenant:
        raise AgencoveryError(
            ErrorCode.TENANT_MISMATCH,
            f"claim returned tenant {run.tenant!r} for requested {expected_tenant!r}",
        )
    tenant = expected_tenant
    lease = LeaseKeeper(
        store,
        tenant=tenant,
        run_id=run.run_id,
        generation=run.generation,
        lease_seconds=lease_seconds,
    )
    if run.cancel_requested:
        return _stop(lease, RunState.CANCELLED, None, {})
    if run.state == RunState.RUNNING:
        return RecoveryResult(
            run,
            lease,
            EffectRunner(lease, admission=admission, payload_policy=payload_policy),
            None,
            False,
        )
    checkpoint = lease.call(store.latest_checkpoint, run.run_id, tenant=tenant)
    since = max(checkpoint.seq - 1, 0) if checkpoint else 0
    events = lease.call(store.read_events, run.run_id, tenant=tenant, after_seq=since)
    try:
        check_chain(run.run_id, events)
        lease.call(store.verify_chain, run.run_id, tenant=tenant)
    except AgencoveryError as error:
        if error.code != ErrorCode.CHAIN_BROKEN:
            raise
        return _stop(lease, RunState.FAILED, ErrorCode.CHAIN_BROKEN, {"detail": error.detail})
    state_payload: bytes | None = None
    if checkpoint is not None:
        seq = checkpoint.seq
        try:
            state_payload = lease.call(
                store.get_payload, checkpoint.state_payload_digest, tenant=tenant
            )
        except AgencoveryError as error:
            if error.code not in PAYLOAD_MISSING_CODES:
                raise
            return _stop(lease, RunState.LOST, ErrorCode.SNAPSHOT_MISSING, {"checkpoint_seq": seq})
        stored = lease.call(store.put_payload, tenant=tenant, data=state_payload)
        if stored != checkpoint.state_payload_digest:
            return _stop(
                lease, RunState.FAILED, ErrorCode.RESTORE_DIGEST_MISMATCH, {"checkpoint_seq": seq}
            )
        if checkpoint.blob_digest is not None:
            if snapshotter is None or workspace is None:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "snapshotter and workspace")
            try:
                got = snapshotter.restore(checkpoint.blob_digest, workspace)
            except AgencoveryError as error:
                if error.code in MISSING_CODES:
                    return _stop(
                        lease, RunState.LOST, ErrorCode.SNAPSHOT_MISSING, {"checkpoint_seq": seq}
                    )
                if error.code in FAILED_RESTORE_CODES:
                    return _stop(lease, RunState.FAILED, error.code, {"checkpoint_seq": seq})
                raise
            if got != checkpoint.workspace_digest:
                return _stop(
                    lease,
                    RunState.FAILED,
                    ErrorCode.RESTORE_DIGEST_MISMATCH,
                    {"checkpoint_seq": seq},
                )
        lease.call(
            store.append_engine_event,
            run.run_id,
            lease.generation,
            tenant=tenant,
            kind=EventKind.RESTORED.value,
            body={
                "checkpoint_seq": seq,
                "blob_digest": checkpoint.blob_digest,
                "workspace_digest": checkpoint.workspace_digest,
            },
        )
    view = fold(run.run_id, events, FoldView(run.run_id, last_seq=since))
    outcome = resolve_open_intents(lease, view, policy, reconciler, payload_policy)
    current = lease.call(store.get_run, run.run_id, tenant=tenant)
    if outcome.review_key is not None:
        return RecoveryResult(current, lease, None, state_payload, checkpoint is not None)
    lease.call(
        store.append_engine_event,
        run.run_id,
        lease.generation,
        tenant=tenant,
        kind=EventKind.RESUMED.value,
        body={
            "generation": lease.generation,
            "checkpoint_seq": checkpoint.seq if checkpoint else 0,
            "resolved": len(outcome.resolved),
        },
    )
    again = lease.call(store.read_events, run.run_id, tenant=tenant, after_seq=since)
    view = fold(run.run_id, again, FoldView(run.run_id, last_seq=since))
    current = lease.call(store.get_run, run.run_id, tenant=tenant)
    return RecoveryResult(
        current,
        lease,
        EffectRunner(lease, view, admission, payload_policy),
        state_payload,
        checkpoint is not None,
    )
