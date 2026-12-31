"""Sample software build with 6 steps. A new worker continues it after a kill."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bench.fake_broker import FakeBroker

from agencovery.adapters import Session, open_session
from agencovery.engine.progress import record_progress
from agencovery.model import EffectClass, digest_of
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock

TENANT = "T-BUILD"
REVISION = "rev-build-1"
STEPS = ("brief", "context", "code", "test", "review", "commit")
KILL_WAIT_SECONDS = 120.0
SOURCE = "def book(quantity):\n    return 'BOOKED' if quantity > 0 else 'REJECTED'\n"
Hook = Callable[[str], None]


def open_store(root: Path) -> SqliteStore:
    # Sample: Two workers open the same agc.db and read the same clock file.
    return SqliteStore(str(root / "agc.db"), clock=FileClock(root / "clock"))


def create_build(store: SqliteStore, request_key: str = "BUILD-1") -> str:
    # Sample: Make BUILD-1. A second call gives the same run.
    return store.create_run(
        tenant=TENANT,
        request_key=request_key,
        spec_digest=digest_of("S-BUILD"),
        pins={"model": "none"},
        code_revision=REVISION,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-build",
        max_resumes=20,
    )


def run_build(session: Session, root: Path, hook: Hook) -> None:
    # Sample: Restore done=3. Do steps test, review and commit. Skip brief, context and code.
    done = int((session.restored_state() or {"done": 0})["done"])
    target = FakeBroker(root / "target.db", keys_supported=True)
    source = root / "booking.py"

    def note_call(name: str) -> None:
        with (root / "calls.log").open("a", encoding="ascii") as log:
            log.write(name + "\n")

    def ask_model(name: str) -> dict[str, Any]:
        note_call(name)
        hook(f"{name}:inside")
        return {"step": name, "text": f"{name} is done"}

    def read_context(name: str) -> dict[str, Any]:
        note_call(name)
        hook(f"{name}:inside")
        return {"step": name, "rule": "quantity must be more than 0"}

    def write_code(name: str) -> dict[str, Any]:
        note_call(name)
        source.write_text(SOURCE, encoding="ascii")
        hook(f"{name}:inside")
        return {"step": name, "digest": digest_of(SOURCE)}

    def send(name: str, effect_key: str) -> dict[str, Any]:
        note_call(name)
        row = target.book(key=effect_key, lot=name, shares=1, tenant=TENANT)
        hook(f"{name}:inside")
        return {"step": name, "row": row}

    work: dict[str, tuple[EffectClass, Callable[..., dict[str, Any]]]] = {
        "brief": (EffectClass.MODEL_CALL, ask_model),
        "context": (EffectClass.PURE_READ, read_context),
        "code": (EffectClass.LOCAL_WRITE, write_code),
        "test": (EffectClass.EXTERNAL_IDEMPOTENT, send),
        "review": (EffectClass.MODEL_CALL, ask_model),
        "commit": (EffectClass.EXTERNAL_IDEMPOTENT, send),
    }
    for number, name in enumerate(STEPS, start=1):
        if number <= done:
            continue
        safety_class, action = work[name]
        session.effect(safety_class, step=name)(action)(name)
        session.checkpoint({"done": number})
        record_progress(session.result.lease, number, len(STEPS))
        hook(f"{name}:after")
    session.end()


def main(argv: list[str]) -> int:
    # Sample: Run with --stop-at code:inside. Write the marker after the file. Wait for the kill.
    top = argparse.ArgumentParser()
    top.add_argument("--root", type=Path, required=True)
    top.add_argument("--worker", required=True)
    top.add_argument("--stop-at", default="")
    args = top.parse_args(argv)
    root: Path = args.root

    def hook(point: str) -> None:
        if point == args.stop_at:
            (root / "stopped").write_text(point, encoding="ascii")
            time.sleep(KILL_WAIT_SECONDS)

    store = open_store(root)
    try:
        session = open_session(
            store, tenant=TENANT, worker=args.worker, code_revisions=[REVISION], lease_seconds=30
        )
        if session is None:
            return 3
        with session:
            run_build(session, root, hook)
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
