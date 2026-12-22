from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agencovery.engine.fold import FoldedEffect, FoldView, fold
from agencovery.model import (
    END_STATES,
    AgencoveryError,
    EffectRecord,
    EffectState,
    ErrorCode,
    EventKind,
    require_tenant,
)
from agencovery.ports import BlobStore, RunStore

SWEEP_ACTOR = "agencovery-sweep"
ORPHAN_REASON = "orphan blob: no checkpoint reference"
PROJECTION_FIELDS = (
    "state",
    "outcome",
    "decision",
    "reservation",
    "reserved_micro_usd",
    "charged_micro_usd",
)


@dataclass(frozen=True)
class BlobEntry:
    digest: str
    created_at: datetime


@dataclass
class SweepReport:
    expired_runs: list[str] = field(default_factory=list)
    deleted_blobs: list[str] = field(default_factory=list)
    missing_blobs: list[str] = field(default_factory=list)
    kept_blobs: int = 0
    projection_mismatches: list[str] = field(default_factory=list)
    open_intents_in_ended_runs: list[tuple[str, int]] = field(default_factory=list)


def _segments(run_id: str, events: list[Any]) -> dict[tuple[str, int], FoldedEffect]:
    # Sample: Run with C1 and 3 effects after it. Get the effects of both segments in one map.
    found: dict[tuple[str, int], FoldedEffect] = {}
    view = FoldView(run_id)
    for event in events:
        if event.kind == EventKind.CHECKPOINT:
            found.update(view.effects)
        view = fold(run_id, [event], view)
    found.update(view.effects)
    return found


def _mismatches(
    run_id: str, folded: dict[tuple[str, int], FoldedEffect], rows: list[EffectRecord]
) -> list[str]:
    # Sample: The row of lot 1 shows charge 7. The fold shows 0. Get "run:key:1:charged_micro_usd".
    found: list[str] = []
    stored = {(r.effect_key, r.attempt): r for r in rows}
    for slot in sorted(set(folded) | set(stored)):
        want, row = folded.get(slot), stored.get(slot)
        if want is None or row is None:
            found.append(f"{run_id}:{slot[0]}:{slot[1]}:missing")
            continue
        theirs = {
            "state": want.state,
            "outcome": want.outcome,
            "decision": want.decision,
            "reservation": want.reservation,
            "reserved_micro_usd": want.reserve_micro_usd,
            "charged_micro_usd": want.charge_micro_usd,
        }
        for name in PROJECTION_FIELDS:
            if theirs[name] != getattr(row, name):
                found.append(f"{run_id}:{slot[0]}:{slot[1]}:{name}")
    return found


def sweep(
    store: RunStore,
    *,
    now: datetime,
    tenant: str | None = None,
    global_maintenance: bool = False,
    runs: Iterable[tuple[str, str]] | None = None,
    blobs: BlobStore | None = None,
    candidates: Iterable[BlobEntry] = (),
    grace_seconds: int = 3600,
    complete: bool = False,
    sample: int = 100,
) -> SweepReport:
    # Sample: Sweep after W1 died in R-TRADE-0042. The run is PENDING with wait code LEASE_EXPIRED.
    # Sample: Blob D9 has no checkpoint and is 2 hours old. Delete it with actor and reason.
    # Sample: Blob D8 is 5 minutes old. Keep it. A checkpoint row can still come.
    # Sample: Run list holds 1 of 2 runs and complete is False. Delete no blob. Keep all.
    # Sample: Sweep as T-ACME without global_maintenance. Never touch T-BETA runs or delete blobs.
    if tenant is None and not global_maintenance:
        raise AgencoveryError(
            ErrorCode.TENANT_SCOPE_REQUIRED,
            "sweep requires tenant or explicit global_maintenance=True",
        )
    scoped_tenant = require_tenant(tenant) if tenant is not None else None
    known = list(runs) if runs is not None else None
    if scoped_tenant is not None and known is not None:
        for run_tenant, run_id in known:
            if run_tenant != scoped_tenant:
                raise AgencoveryError(
                    ErrorCode.TENANT_MISMATCH,
                    f"run {run_id} belongs to {run_tenant!r}, outside {scoped_tenant!r}",
                )
    entries = list(candidates)
    if entries and (blobs is None or known is None):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "blobs and runs")
    report = SweepReport(
        expired_runs=list(
            store.sweep(tenant=scoped_tenant, global_maintenance=global_maintenance)
        )
    )
    referenced: set[str] = set()
    for run_tenant, run_id in known or []:
        events = store.read_events(run_id, tenant=run_tenant)
        for event in events:
            blob = event.body.get("blob_digest") if event.kind == EventKind.CHECKPOINT else None
            if isinstance(blob, str):
                referenced.add(blob)
    limit = now - timedelta(seconds=grace_seconds)
    # A partial tenant listing cannot prove a shared blob is orphaned.
    can_delete_blobs = global_maintenance and complete
    for entry in entries:
        if (
            blobs is None
            or not can_delete_blobs
            or entry.digest in referenced
            or entry.created_at > limit
        ):
            report.kept_blobs += 1
            continue
        try:
            blobs.delete(entry.digest, SWEEP_ACTOR, ORPHAN_REASON)
        except AgencoveryError as error:
            if error.code != ErrorCode.BLOB_NOT_FOUND:
                raise
            report.missing_blobs.append(entry.digest)
            continue
        report.deleted_blobs.append(entry.digest)
    for run_tenant, run_id in (known or [])[:sample]:
        events = store.read_events(run_id, tenant=run_tenant)
        rows = store.read_effects(run_id, tenant=run_tenant)
        report.projection_mismatches += _mismatches(run_id, _segments(run_id, events), rows)
        view = store.get_run(run_id, tenant=run_tenant)
        open_count = sum(1 for r in rows if r.state == EffectState.INTENT)
        if view.state in END_STATES and open_count:
            report.open_intents_in_ended_runs.append((run_id, open_count))
    return report
