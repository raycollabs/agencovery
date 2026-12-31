"""Worker that books groups of trades. It can wait for a kill after a booking."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agencovery.adapters import open_session
from agencovery.engine.group import GroupReconciler, send_group
from agencovery.model import ProbeResult, ProbeStatus
from agencovery.store.sqlite import SqliteStore
from agencovery.testing.clock import FileClock
from examples.group_booking.ledger import GroupLedger, trades

TENANT = "T-ACME"
REVISION = "rev-group-1"
SIZE = 500


class Gateway:
    supports_fencing = False

    def __init__(self, ledger: GroupLedger, marker: Path | None) -> None:
        # Sample: Book the group. Write the marker. Wait for the kill before the receipt.
        self.ledger, self.marker = ledger, marker

    def send(self, ctx: Any, request: Mapping[str, Any], cancel: Any) -> Mapping[str, Any]:
        body = self.ledger.book(ctx.provider_idempotency_key, request["rows"])
        if self.marker is not None and request["effect_key"] == "group-2":
            self.marker.write_text("booked", encoding="ascii")
            time.sleep(120)
        return body


class LedgerProbe:
    def __init__(self, ledger: GroupLedger) -> None:
        self.ledger = ledger

    def probe(self, effect_key: str, request: dict[str, Any]) -> ProbeResult:
        # Sample: Ask for group-2 after the kill. The ledger has it. Get FOUND with 500 rows.
        body = self.ledger.find(effect_key)
        if body is None:
            return ProbeResult(ProbeStatus.UNKNOWN)
        return ProbeResult(ProbeStatus.FOUND, body)


def main(argv: list[str]) -> int:
    # Sample: W1 books group-1 and group-2 and dies. W2 books only group-3. Get 1500 bookings.
    top = argparse.ArgumentParser()
    top.add_argument("--root", type=Path, required=True)
    top.add_argument("--worker", required=True)
    top.add_argument("--groups", type=int, default=3)
    top.add_argument("--wait-for-kill", action="store_true")
    args = top.parse_args(argv)
    root: Path = args.root
    ledger = GroupLedger(root / "ledger.db")
    store = SqliteStore(str(root / "agc.db"), clock=FileClock(root / "clock"))
    try:
        session = open_session(
            store,
            tenant=TENANT,
            worker=args.worker,
            code_revisions=[REVISION],
            reconciler=GroupReconciler(LedgerProbe(ledger)),
        )
        if session is None:
            return 3
        counts = []
        with session:
            gateway = Gateway(ledger, root / "marker" if args.wait_for_kill else None)
            for number in range(1, args.groups + 1):
                receipt = send_group(
                    session.runner,
                    effect_key=f"group-{number}",
                    target="ledger",
                    rows=trades(SIZE, start=(number - 1) * SIZE + 1),
                    gateway=gateway,
                )
                counts.append([receipt.state.value, receipt.counts()])
            session.end()
    finally:
        store.close()
    (root / f"{args.worker}.json").write_text(json.dumps(counts), encoding="ascii")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
