from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.engine.sweep import BlobEntry, sweep
from agencovery.model import (
    END_STATES,
    AgencoveryError,
    EventKind,
    Outcome,
    Reservation,
    RunState,
    digest_of,
    effect_key_for,
    sha256_hex,
)

TENANT = "T-ACME"
EXPECTED_BOOKING = "".join(f"B-77 {lot} 100 shares ACME\n" for lot in ("lot-1", "lot-2"))
GRACE = 3600


def broker_rows(path: str) -> list[tuple[str, str]]:
    # Sample: Two lots are booked once each. Get [("R-1:lot-1", "lot-1"), ("R-1:lot-2", "lot-2")].
    con = sqlite3.connect(path)
    try:
        rows = con.execute("SELECT idempotency_key, lot FROM booking ORDER BY id").fetchall()
    finally:
        con.close()
    return [(str(a), str(b)) for a, b in rows]


def workspace_digest(folder: Path) -> str:
    # Sample: A folder with booking.md of two lines gives one digest. A run with no crash agrees.
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    return digest_of(
        [[p.relative_to(folder).as_posix(), sha256_hex(p.read_bytes())] for p in files]
    )


def check_run(
    store: Any,
    *,
    run_id: str,
    broker_path: str,
    blob_dir: str,
    workspace: Path,
    mode: str,
    now: Any,
) -> list[str]:
    # Sample: Run R-1 ends SUCCEEDED with 2 bookings. The 8 checks return an empty list.
    failures: list[str] = []
    run = store.get_run(run_id, tenant=TENANT)
    rows = store.read_effects(run_id, tenant=TENANT)
    ended = run.state in END_STATES
    review = run.state == RunState.NEEDS_REVIEW and run.wait_code is not None
    pending = run.state == RunState.PENDING and run.wait_code is not None
    if not (ended or review or pending):
        failures.append(f"polaris1: state {run.state.value}")
    bookings = broker_rows(broker_path)
    keys = [key for key, _ in bookings]
    if len(set(keys)) != len(keys) and not review:
        failures.append(f"polaris3: duplicate booking without review {keys}")
    if mode == "idem" and len(set(keys)) != len(keys):
        failures.append(f"polaris2: duplicate key {keys}")
    if run.state == RunState.SUCCEEDED and len(bookings) != 2:
        failures.append(f"polaris2: {len(bookings)} bookings for 2 lots")
    generations = [e.generation for e in store.read_events(run_id, tenant=TENANT)]
    if generations != sorted(generations):
        failures.append("polaris9: an event of an older generation follows a newer one")
    try:
        store.verify_chain(run_id, tenant=TENANT)
    except AgencoveryError as error:
        failures.append(f"polaris4: {error.code.value}")
    held = sum(
        r.reserved_micro_usd
        for r in rows
        if r.reservation in (Reservation.HELD, Reservation.HELD_UNKNOWN)
    )
    committed = sum(r.charged_micro_usd for r in rows if r.reservation == Reservation.COMMITTED)
    if held + committed > run.max_micro_usd:
        failures.append(f"polaris6: {held} + {committed} above cap")
    if ended and any(r.reservation == Reservation.HELD for r in rows):
        failures.append("polaris6: HELD reservation in an ended run")
    if run.state == RunState.SUCCEEDED:
        reference = EXPECTED_BOOKING.encode("utf-8")
        wanted = digest_of([["booking.md", sha256_hex(reference)]])
        if workspace_digest(workspace) != wanted:
            failures.append("polaris7: workspace digest differs")
    failures += _sweep_checks(store, run_id, blob_dir, now)
    return failures


def _sweep_checks(store: Any, run_id: str, blob_dir: str, now: Any) -> list[str]:
    # Sample: Blob D9 has no checkpoint. The sweep deletes it. No orphan stays.
    blobs = FilesystemBlobStore(blob_dir)
    old = now - timedelta(seconds=GRACE * 2)
    entries = [BlobEntry(d, old) for d in blobs.list_digests()]
    report = sweep(
        store,
        now=now,
        global_maintenance=True,
        runs=[(TENANT, run_id)],
        blobs=blobs,
        candidates=entries,
        grace_seconds=GRACE,
        complete=True,
    )
    failures = [f"polaris5: {item}" for item in report.projection_mismatches]
    referenced = {
        e.body.get("blob_digest")
        for e in store.read_events(run_id, tenant=TENANT)
        if e.kind == EventKind.CHECKPOINT
    }
    failures += [
        f"polaris8: orphan blob {d[:12]}" for d in blobs.list_digests() if d not in referenced
    ]
    return failures


def check_supersede(store: Any, run_id: str) -> list[str]:
    # Sample: Supersede at generation 2. Recover at generation 3. One receipt for each g2 key.
    rows = store.read_effects(run_id, tenant=TENANT)
    failures: list[str] = []
    for step in ("rule-dr7", "model-1"):
        wanted = effect_key_for(run_id, 0, f"{step}~g2")
        stray = effect_key_for(run_id, 0, f"{step}~g3")
        done = [r for r in rows if r.effect_key == wanted and r.outcome == Outcome.OK]
        if len(done) != 1:
            failures.append(f"supersede: {len(done)} receipts for {step}~g2")
        if any(r.effect_key == stray for r in rows):
            failures.append(f"supersede: a key {step}~g3 exists")
    return failures


def booking_count(path: str) -> int:
    # Sample: Two lots booked once each. Get 2.
    return len(broker_rows(path))
