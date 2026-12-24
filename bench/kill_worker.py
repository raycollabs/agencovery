from __future__ import annotations

import json
import time
import traceback
from pathlib import Path
from typing import Any

from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.engine.checkpoint import Checkpointer
from agencovery.engine.effects import EffectResult
from agencovery.engine.recovery import recover
from agencovery.model import EffectClass, ProbeResult, ProbeStatus, RunState
from agencovery.snapshot.tar import TarSnapshotter
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import BASE, FileClock
from agencovery.testing.faults import (
    FaultBlobStore,
    FaultPlan,
    FaultPoint,
    FaultSnapshotter,
    FaultStore,
    Trigger,
    effect_hook,
)
from agencovery.testing.remote import connect
from bench.fake_broker import FakeBroker
from bench.scripted_model import ScriptedModel

TENANT = "T-ACME"
LOTS = ("lot-1", "lot-2")
RESERVE = 20_000
CHARGE = 12_000
REPLIES = ["Buy 100 shares of ACME as lot-1.", "Buy 100 shares of ACME as lot-2."]
PROFILE = "deepseek-flash"


class BrokerReconciler:
    def __init__(self, broker: FakeBroker) -> None:
        # Sample: Probe B-77:lot-1 after the booking. Get FOUND with the booking id.
        self._broker = broker

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        found = self._broker.probe(effect_key)
        if found is None:
            return ProbeResult(ProbeStatus.NOT_FOUND, {"definitive": True})
        return ProbeResult(ProbeStatus.FOUND, {"booking_id": found["id"], "lot": found["lot"]})


def open_postgres(dsn: str, schema: str, clock: FileClock) -> Any:
    # Sample: Open schema agc_k7 with the clock file at +3 s. The store clock reads 3 s ahead.
    from agencovery.store.postgres import PostgresStore

    return PostgresStore(dsn, schema=schema, clock_shift=lambda: (clock() - BASE).total_seconds())


def open_store(cfg: dict[str, Any]) -> Any:
    # Sample: Open the SQLite file of seed 7 in a second process. Both workers share one file.
    if cfg["store"] == "sqlite":
        return SqliteStore(cfg["store_path"], clock=FileClock(cfg["clock_path"]))
    if cfg["store"] == "postgres":
        return open_postgres(cfg["pg_dsn"], cfg["pg_schema"], FileClock(cfg["clock_path"]))
    return connect(cfg["store_address"], cfg["store_id"], cfg["store_authkey"])


def mark(folder: Path, name: str, body: dict[str, Any]) -> None:
    # Sample: Write "W2.resumed" with the wall time. The parent reads it after the kill.
    temporary = folder / f"{name}.tmp"
    temporary.write_text(json.dumps(body), encoding="ascii")
    temporary.replace(folder / name)


def booking_text(done: int) -> str:
    # Sample: Done 1 lot gives one line for lot-1. Done 2 gives two lines.
    return "".join(f"B-77 {lot} 100 shares ACME\n" for lot in LOTS[:done])


def worker_main(cfg: dict[str, Any]) -> None:
    folder = Path(cfg["folder"])
    name = cfg["worker"]
    try:
        outcome = run_worker(cfg, folder)
        mark(folder, f"{name}.done", outcome)
    except BaseException:
        mark(folder, f"{name}.error", {"trace": traceback.format_exc()})
        raise SystemExit(1) from None


def run_worker(cfg: dict[str, Any], folder: Path) -> dict[str, Any]:
    # Sample: W1 books lot-1 and lot-2. After a kill, W2 resumes and ends SUCCEEDED.
    name = cfg["worker"]
    plan = None
    if cfg["point"] and cfg["point"] != "TIME":
        plan = FaultPlan(FaultPoint(cfg["point"]), cfg["hit"])
    trigger = Trigger(plan, folder / f"{name}.reached")
    store = FaultStore(open_store(cfg), trigger)
    blobs = FaultBlobStore(FilesystemBlobStore(cfg["blob_dir"]), trigger)
    snapshotter = FaultSnapshotter(TarSnapshotter(blobs), trigger)
    workspace = Path(cfg["workspace"])
    workspace.parent.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(exist_ok=True)
    broker = FakeBroker(cfg["broker_path"], keys_supported=cfg["mode"] == "idem")
    reconciler = BrokerReconciler(broker) if cfg["mode"] == "unsafe_probe" else None
    found = recover(
        store,
        tenant=TENANT,
        worker=name,
        code_revisions=[cfg["revision"]],
        workspace=workspace,
        snapshotter=snapshotter,
        reconciler=reconciler,
        lease_seconds=cfg["lease"],
    )
    if found is None:
        return {"result": "idle"}
    mark(
        folder,
        f"{name}.resumed",
        {"at": time.time(), "state": found.run.state.value, "deadline": found.run.lease_until},
    )
    if found.runner is None:
        return {"result": found.run.state.value}
    turn = json.loads(found.state_payload)["turn"] if found.state_payload else 0
    checkpointer = Checkpointer(found.runner, snapshotter, workspace)
    model = ScriptedModel(REPLIES, seed=cfg["seed"], profile="fixed")
    replies = model.run(len(LOTS))
    safety = (
        EffectClass.EXTERNAL_IDEMPOTENT if cfg["mode"] == "idem" else EffectClass.EXTERNAL_UNSAFE
    )
    pace = cfg["pace_ms"] / 1000

    def effect(
        step: str, kind: EffectClass, request: dict[str, Any], call: Any, reserve: int = 0
    ) -> None:
        found.lease.heartbeat_once()
        if pace:
            time.sleep(pace)
        found.runner.run_effect(  # type: ignore[union-attr]
            step=step,
            safety_class=kind,
            request=request,
            call=effect_hook(trigger, call),
            reserve_micro_usd=reserve,
        )

    while turn < len(LOTS):
        lot = LOTS[turn]
        if turn == 0:
            rule = {"rule": "DR-7", "text": cfg["rule_text"]}
            effect(
                "rule-dr7", EffectClass.PURE_READ, rule, lambda key, body=rule: EffectResult(body)
            )
        reply = replies[turn][0]
        effect(
            f"model-{turn + 1}",
            EffectClass.MODEL_CALL,
            {"route": PROFILE, "prompt": f"P-1:{turn}"},
            lambda key, reply=reply: EffectResult({"reply": reply}, CHARGE),
            RESERVE,
        )

        def book(key: str, lot: str = lot) -> EffectResult:
            booking = broker.book(key=key, lot=lot, shares=100, tenant=TENANT)
            return EffectResult({"booking_id": booking, "lot": lot})

        effect(lot, safety, {"order": "B-77", "lot": lot, "shares": 100}, book)

        def write(key: str, done: int = turn + 1) -> EffectResult:
            (workspace / "booking.md").write_bytes(booking_text(done).encode("utf-8"))
            return EffectResult({"file": "booking.md", "lots": done})

        effect(f"write-{turn + 1}", EffectClass.LOCAL_WRITE, {"file": "booking.md"}, write)
        turn += 1
        checkpointer.take({"turn": turn})
    found.lease.call(
        found.lease.store.end,
        found.lease.run_id,
        found.lease.generation,
        tenant=TENANT,
        state=RunState.SUCCEEDED,
        code=None,
    )
    return {"result": RunState.SUCCEEDED.value}
