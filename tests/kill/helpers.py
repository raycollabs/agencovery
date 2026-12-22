from __future__ import annotations

import multiprocessing
import time
from pathlib import Path
from typing import Any

from agencovery.model import ErrorCode
from agencovery.testing.clock import FileClock
from agencovery.testing.faults import FaultPlan, FaultPoint, Trigger
from agencovery.testing.remote import connect


def read_clock(path: str, out: Any) -> None:
    # Sample: A second process reads clock.txt after the parent advanced 3 s. It reports 10:00:03.
    out.put(FileClock(path)().isoformat())


def read_run(address: Any, authkey: bytes, store_id: str, run_id: str, out: Any) -> None:
    # Sample: A second process reads R-1 of tenant T-ACME from the host. It reports the state.
    store = connect(address, store_id, authkey)
    out.put(store.get_run(run_id, tenant="T-ACME").state.value)


def wait_at_point(folder: str) -> None:
    # Sample: Reach AFTER_RECEIPT on the first hit. Write the marker. Wait for the kill.
    trigger = Trigger(FaultPlan(FaultPoint.AFTER_RECEIPT, 0), Path(folder) / "marker")
    trigger.hit(FaultPoint.AFTER_RECEIPT)
    time.sleep(1)


def in_child(target: Any, *args: Any) -> Any:
    # Sample: Run read_clock in a spawned process. Get its answer from the queue.
    context = multiprocessing.get_context("spawn")
    out = context.Queue()
    process = context.Process(target=target, args=(*args, out))
    process.start()
    answer = out.get(timeout=60)
    process.join(30)
    return answer


CODE = ErrorCode.RUN_NOT_FOUND


def wait_for_marker(folder: Path, seconds: float = 60.0) -> bool:
    # Sample: A child writes "marker" at its fault point. Return True within 60 s.
    deadline = time.monotonic() + seconds
    while not (folder / "marker").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return (folder / "marker").exists()


def redactor_worker(folder: str, name: str, known: list[str]) -> None:
    # Sample: W1 books lot-1 with known value A and waits for the kill. W2 has known value B.
    from bench.fake_broker import FakeBroker

    from agencovery.adapters import open_session
    from agencovery.model import AgencoveryError, EffectClass
    from agencovery.redact.rules import RuleRedactor
    from agencovery.store.sqlite import SqliteStore

    base = Path(folder)
    store = SqliteStore(str(base / "agc.db"), clock=FileClock(base / "clock.txt"))
    broker = FakeBroker(base / "broker.db", keys_supported=True)
    session = open_session(
        store,
        tenant="T-ACME",
        worker=name,
        code_revisions=["rev-a1"],
        redactor=RuleRedactor(known=frozenset(known)),
    )
    assert session is not None

    def book(lot: str, effect_key: str) -> dict[str, Any]:
        broker.book(key=effect_key, lot=lot, shares=100, tenant="T-ACME")
        return {"lot": lot}

    try:
        session.effect(EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")(book)("lot-1")
        (base / f"{name}.booked").write_text("ok", encoding="ascii")
        if name == "W1":
            time.sleep(60)
        (base / f"{name}.result").write_text("ok", encoding="ascii")
    except AgencoveryError as error:
        (base / f"{name}.result").write_text(f"{error.code.value} {error.detail}", encoding="ascii")


def timer_worker(folder: str, name: str, seconds: int) -> None:
    # Sample: W1 claims B-77, sets timer T-1 for 60 s later, writes "W1.set" and waits for the kill.
    from datetime import timedelta

    from agencovery.engine.lease import LeaseKeeper
    from agencovery.engine.waits import set_timer
    from agencovery.store.sqlite import SqliteStore

    base = Path(folder)
    clock = FileClock(base / "clock.txt")
    store = SqliteStore(str(base / "agc.db"), clock=clock)
    claim = store.claim(tenant="T-ACME", worker=name, code_revisions=["rev-a1"], lease_seconds=30)
    assert claim is not None
    lease = LeaseKeeper(
        store,
        tenant="T-ACME",
        run_id=claim.run.run_id,
        generation=claim.run.generation,
    )
    set_timer(lease, "T-1", clock() + timedelta(seconds=seconds))
    (base / f"{name}.set").write_text("ok", encoding="ascii")
    time.sleep(60)


def burn() -> None:
    # Sample: Run an endless integer loop. The process uses one CPU core until the parent stops it.
    value = 0
    while True:
        value = (value * 31 + 7) % 1000003
