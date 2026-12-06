import argparse
import socket
import sys
import time
from pathlib import Path
from typing import Any

from bench.fake_broker import FakeBroker
from bench.scripted_model import ScriptedModel

from agencovery.adapters import Session, open_session
from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.snapshot.tar import TarSnapshotter
from agencovery.store.sqlite import SqliteStore
from examples.trade_booking.agent import CODE_REVISION, REPLIES, TENANT, run_trade_booking

CLAIM_WAIT_SECONDS = 30.0
KILL_WAIT_SECONDS = 60.0


def forbid_network() -> None:
    # Sample: Open a socket to a host. Raise OSError. The worker never talks to a network.
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise OSError("network is off in the demo")

    socket.socket.connect = refuse  # type: ignore[method-assign,assignment]
    socket.create_connection = refuse  # type: ignore[assignment]


def claim_with_wait(
    store: SqliteStore, worker: str, lease: int, snapshotter: TarSnapshotter, workspace: Path
) -> Session:
    # Sample: W2 asks at 0.0 s and gets none. The lease of W1 ends at 3 s. W2 claims at 3.3 s.
    deadline = time.monotonic() + CLAIM_WAIT_SECONDS
    while time.monotonic() < deadline:
        session = open_session(
            store,
            tenant=TENANT,
            worker=worker,
            code_revisions=[CODE_REVISION],
            workspace=workspace,
            snapshotter=snapshotter,
            lease_seconds=lease,
        )
        if session is not None:
            return session
        time.sleep(0.3)
    raise SystemExit("no run to claim")


def main(argv: list[str]) -> int:
    # Sample: Start W1 with --die-after lot-1. It books lot-1, writes the marker, waits for a kill.
    top = argparse.ArgumentParser()
    top.add_argument("--root", type=Path, required=True)
    top.add_argument("--worker", required=True)
    top.add_argument("--lease", type=int, default=3)
    top.add_argument("--die-after")
    args = top.parse_args(argv)
    forbid_network()
    root: Path = args.root
    store = SqliteStore(str(root / "agc.db"))
    snapshotter = TarSnapshotter(FilesystemBlobStore(root / "blobs"))
    broker = FakeBroker(root / "broker.db", keys_supported=True)
    workspace = root / f"workspace-{args.worker}"
    model = ScriptedModel(REPLIES, seed=7, profile="fixed")

    def after_booking(lot: str) -> None:
        if lot == args.die_after:
            (root / "booked.marker").write_text(lot, encoding="utf-8")
            time.sleep(KILL_WAIT_SECONDS)

    session = claim_with_wait(store, args.worker, args.lease, snapshotter, workspace)
    with session:
        run_trade_booking(session, broker, model, workspace, after_booking)
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
