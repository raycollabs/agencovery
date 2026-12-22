import json
import shlex
import sqlite3
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agencovery.engine.status import RunStatus, check_recoverable, describe_run
from agencovery.engine.sweep import BlobEntry, sweep
from agencovery.engine.unknown import resolve_review
from agencovery.model import AgencoveryError, Decision, ErrorCode, RunState
from agencovery.ports import RunStore
from agencovery.registry import default_registry
from agencovery.store.sqlite import DESCRIPTOR as SQLITE
from agencovery.store.sqlite.migrate import connect, latest_version, migrate

Out = Callable[[str], None]


def open_store(url: str) -> RunStore:
    # Sample: Open "sqlite:///work/agc.db". Get a store. Open "ftp://x". Raise STORE_UNAVAILABLE.
    # Sample: Open "sqlite:rel.db". Raise BAD_ARGUMENT. Only "sqlite:///" forms are valid.
    if url.startswith("sqlite:") and not url.startswith("sqlite:///"):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "use sqlite:///PATH")
    default_registry.register(SQLITE)
    return default_registry.open_store(url)


def run_pairs(
    store: RunStore, tenant: str | None, ids: list[str], every: bool
) -> list[tuple[str, str]]:
    # Sample: Ask for all runs of T-ACME in a SQLite store. Get its (tenant, run_id) pairs.
    found: list[tuple[str, str]] = []
    if every:
        lister = getattr(store, "list_run_ids", None)
        if lister is None:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "store cannot list runs")
        found += lister(tenant)
    if ids and tenant is None:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "tenant")
    found += [(tenant or "", run_id) for run_id in ids]
    return found


def run_runs(store: RunStore, tenant: str | None, ids: list[str], every: bool, out: Out) -> int:
    # Sample: List 2 runs. Print one line each: run, tenant, state, generation, resumes, code.
    for who, run_id in run_pairs(store, tenant, ids, every or not ids):
        run = store.get_run(run_id, tenant=who)
        code = run.end_code or run.wait_code
        out(
            f"{run.run_id} {run.tenant} {run.state.value} gen={run.generation} "
            f"resumes={run.resume_count}/{run.max_resumes} code={code.value if code else '-'}"
        )
    return 0


def run_inspect(store: RunStore, tenant: str, run_id: str, out: Out) -> int:
    # Sample: Inspect R-TRADE-0042. Print the run, each event and each effect. Print no payload.
    run = store.get_run(run_id, tenant=tenant)
    out(f"run {run.run_id} tenant={run.tenant} state={run.state.value} generation={run.generation}")
    out(f"owner={run.owner or '-'} lease_until={run.lease_until or '-'} last_seq={run.last_seq}")
    out(
        f"budget cap={run.max_micro_usd} held={run.reserved_micro_usd} "
        f"charged={run.charged_micro_usd}"
    )
    for event in store.read_events(run_id, tenant=tenant):
        key = (event.effect_key or "-")[:12]
        out(f"event {event.seq} g{event.generation} {event.kind} key={key} attempt={event.attempt}")
    for effect in store.read_effects(run_id, tenant=tenant):
        outcome = effect.outcome.value if effect.outcome else "-"
        out(
            f"effect {effect.effect_key[:12]} attempt={effect.attempt} "
            f"{effect.safety_class.value} {effect.state.value} outcome={outcome} "
            f"charged={effect.charged_micro_usd}"
        )
    return 0


def run_resolve(
    store: RunStore,
    *,
    tenant: str,
    run_id: str,
    effect_key: str,
    decision: str,
    actor: str,
    result_json: str | None,
    stop_state: str,
    out: Out,
) -> int:
    # Sample: O-7 says lot-1 HAPPENED for B-77. The run goes to PENDING. Print the new state.
    # Sample: Give --decision BOGUS. Raise BAD_ARGUMENT with detail "--decision". No traceback.
    try:
        result = json.loads(result_json) if result_json else None
    except ValueError as error:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--result-json is not JSON") from error
    try:
        chosen = Decision(decision)
    except ValueError as error:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--decision") from error
    try:
        stop = RunState(stop_state)
    except ValueError as error:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "--stop-state") from error
    resolve_review(
        store,
        tenant=tenant,
        run_id=run_id,
        effect_key=effect_key,
        decision=chosen,
        actor=actor,
        result=result,
        stop_state=stop,
    )
    out(f"resolved {run_id} state={store.get_run(run_id, tenant=tenant).state.value}")
    return 0


def run_migrate(url: str, out: Out) -> int:
    # Sample: Migrate a new file. Print "migrated 0 -> 2". Migrate again. Print "migrated 2 -> 2".
    # Sample: Give "sqlite:rel.db". Raise BAD_ARGUMENT. Only "sqlite:///" forms are valid.
    if not url.startswith("sqlite:///"):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "use sqlite:///PATH")
    path = url.removeprefix("sqlite://")
    if len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    conn = connect(path)
    try:
        before = int(conn.execute("PRAGMA user_version").fetchone()[0])
        after = migrate(conn)
    except sqlite3.Error as error:
        raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from error
    finally:
        conn.close()
    out(f"migrated {before} -> {after} (latest {latest_version()})")
    return 0


def blob_entries(root: Path) -> list[BlobEntry]:
    # Sample: A blob folder holds 2 files. Get 2 entries with the file time as created_at.
    from agencovery.blob.filesystem import FilesystemBlobStore

    blobs = FilesystemBlobStore(root)
    found = []
    for digest in blobs.list_digests():
        stamp = (root / digest[:2] / digest).stat().st_mtime
        found.append(BlobEntry(digest, datetime.fromtimestamp(stamp, UTC)))
    return found


def run_sweep(
    store: RunStore,
    *,
    runs: list[tuple[str, str]],
    blob_root: Path | None,
    grace_seconds: int,
    complete: bool,
    out: Out,
) -> int:
    # Sample: Sweep with blobs and no --complete. Delete no blob. Print the kept count.
    blobs: Any = None
    entries: list[BlobEntry] = []
    if blob_root is not None:
        from agencovery.blob.filesystem import FilesystemBlobStore

        blobs = FilesystemBlobStore(blob_root)
        entries = blob_entries(blob_root)
    report = sweep(
        store,
        now=datetime.now(UTC),
        global_maintenance=True,
        runs=runs or None,
        blobs=blobs,
        candidates=entries,
        grace_seconds=grace_seconds,
        complete=complete,
    )
    out(f"expired_runs={len(report.expired_runs)} " + " ".join(report.expired_runs))
    out(
        f"blobs deleted={len(report.deleted_blobs)} missing={len(report.missing_blobs)} "
        f"kept={report.kept_blobs} complete={complete}"
    )
    for line in report.projection_mismatches:
        out(f"mismatch {line}")
    for run_id, count in report.open_intents_in_ended_runs:
        out(f"open_intents {run_id} count={count}")
    return 0


def format_status(item: RunStatus) -> str:
    # Sample: Run J-5 at 50 percent with a dead lease. Print "J-5 CRASHED RUNNING 50%".
    percent = "unknown" if item.progress is None else f"{item.progress.percent}%"
    return (
        f"{item.run_id} {item.health} {item.state} {percent} "
        f"gen={item.generation} resumes={item.resumes} open_effects={item.effects_open} "
        f"agent={item.principal}"
    )


def run_status(store: RunStore, tenant: str | None, out: Out, principal: str | None = None) -> int:
    # Sample: List 10 runs. Print one line each with health, state, percent and agent.
    # Sample: Principal "A-PX". Print only the runs of A-PX.
    now = datetime.now(UTC)
    for who, run_id in run_pairs(store, tenant, [], True):
        item = describe_run(store, who, run_id, now)
        if not principal or item.principal == principal:
            out(format_status(item))
    return 0


def worker_command(template: str, item: RunStatus) -> list[str]:
    # Sample: Template "python w.py --job {revision}" and revision rev-job-04. Get 4 words.
    fields = {
        "run_id": item.run_id,
        "tenant": item.tenant,
        "revision": item.code_revision,
        "generation": str(item.generation + 1),
        "worker": f"R{item.generation + 1}-{item.run_id[-6:]}",
    }
    return [word.format(**fields) for word in shlex.split(template)]


def run_recover(store: RunStore, tenant: str, run_id: str, template: str, out: Out) -> int:
    # Sample: Run J-5 is CRASHED. Start the worker from the template. Print its command.
    # Sample: Run J-3 has a live lease. Raise RUN_NOT_RECOVERABLE. Start no process.
    item = describe_run(store, tenant, run_id, datetime.now(UTC))
    check_recoverable(item)
    command = worker_command(template, item)
    subprocess.Popen(command)  # noqa: S603
    out(f"recovery started for {run_id}: {' '.join(command)}")
    return 0


def run_dashboard(
    url: str, tenant: str, template: str, port: int, max_parallel: int, out: Out
) -> int:
    # Sample: Start the page on 127.0.0.1 port 8765 for tenant T-JOBS. Stop with Ctrl+C.
    from agencovery.dashboard import make_server

    server = make_server("127.0.0.1", port, lambda: open_store(url), tenant, template, max_parallel)
    out(f"dashboard: http://127.0.0.1:{server.server_address[1]}/ (Ctrl+C stops it)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        out("dashboard stopped")
    finally:
        server.stop_workers()
        server.server_close()
    return 0


def run_check(
    store: RunStore,
    tenant: str | None,
    batch: str | None,
    limits: Any,
    form: str,
    on_alert: str | None,
    out: Out,
    principal: str | None = None,
) -> int:
    # Sample: 10 runs, 2 CRASHED, limit 0. Print the ALERT line. Run the alert command. Return 2.
    from agencovery.engine import check

    now = datetime.now(UTC)
    items = [describe_run(store, who, rid, now) for who, rid in run_pairs(store, tenant, [], True)]
    result = check.check_runs(check.select_batch(items, batch, principal), limits)
    show = {"text": check.as_text, "json": check.as_json, "prom": check.as_prometheus}[form]
    out(show(result, batch))
    if on_alert:
        check.run_alert(on_alert, result, batch)
    return result.level


def run_report(
    store: RunStore,
    tenant: str | None,
    batch: str | None,
    path: Path | None,
    out: Out,
    principal: str | None = None,
) -> int:
    # Sample: Report batch eod to report.json. The file lists each run, its health and resolvers.
    from agencovery.engine import report

    now = datetime.now(UTC)
    items = [describe_run(store, who, rid, now) for who, rid in run_pairs(store, tenant, [], True)]
    text = report.report_text(report.build_report(store, items, batch, now.isoformat(), principal))
    if path is None:
        out(text)
    else:
        path.write_text(text, encoding="utf-8")
        out(f"report written: {path}")
    return 0
