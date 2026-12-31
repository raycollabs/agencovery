"""Extra time that the effect log adds to a booking of many rows in groups."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from examples.group_booking.ledger import GroupLedger, trades

from agencovery.engine.group import GroupState, send_group
from agencovery.engine.recovery import recover
from agencovery.model import RunState, digest_of
from agencovery.store.sqlite import SqliteStore

TENANT = "T-ACME"
REVISION = "rev-group-1"
PG_DSN = "AGENCOVERY_TEST_PG_DSN"


class TimedGateway:
    supports_fencing = False

    def __init__(self, ledger: GroupLedger) -> None:
        # Sample: Send one group. The target needs 5 ms. Seconds goes from 0 to 0.005.
        self.ledger = ledger
        self.seconds = 0.0

    def send(self, ctx: Any, request: Mapping[str, Any], cancel: Any) -> Mapping[str, Any]:
        begin = time.perf_counter()
        body = self.ledger.book(ctx.provider_idempotency_key, request["rows"])
        self.seconds += time.perf_counter() - begin
        return body


def open_store(kind: str, folder: Path) -> Any:
    # Sample: Kind sqlite gives a file in the folder. Kind postgres gives a new schema.
    if kind == "sqlite":
        return SqliteStore(str(folder / "agc.db"))
    import psycopg

    from agencovery.store.postgres import PostgresStore

    schema = f"agc_group_{os.getpid()}"
    with psycopg.connect(os.environ[PG_DSN], autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    return PostgresStore(os.environ[PG_DSN], schema=schema)


def measure(kind: str, rows: int, size: int, groups_per_run: int, folder: Path) -> dict[str, Any]:
    # Sample: 1000000 rows in groups of 500 and 20 groups in a run. Get 2000 groups and 100 runs.
    ledger = GroupLedger(folder / "ledger.db")
    gateway = TimedGateway(ledger)
    store = open_store(kind, folder)
    groups = rows // size
    extra: list[float] = []
    begin = time.perf_counter()
    try:
        for first in range(0, groups, groups_per_run):
            store.create_run(
                tenant=TENANT,
                request_key=f"BATCH-9:{first}",
                spec_digest=digest_of("S-GROUP"),
                pins={},
                code_revision=REVISION,
                max_micro_usd=0,
                requester="U-ANA",
                principal="agent-booking",
            )
            found = recover(store, tenant=TENANT, worker="W1", code_revisions=[REVISION])
            if found is None or found.runner is None:
                raise RuntimeError("no run")
            for number in range(first, min(first + groups_per_run, groups)):
                batch = trades(size, start=number * size + 1)
                target_before, start = gateway.seconds, time.perf_counter()
                receipt = send_group(
                    found.runner,
                    effect_key=f"BATCH-9:{number}",
                    target="ledger",
                    rows=batch,
                    gateway=gateway,
                )
                target = gateway.seconds - target_before
                extra.append(time.perf_counter() - start - target)
                if receipt.state != GroupState.CONFIRMED:
                    raise RuntimeError(receipt.reason)
            found.lease.call(
                store.end,
                found.lease.run_id,
                found.lease.generation,
                tenant=TENANT,
                state=RunState.SUCCEEDED,
                code=None,
            )
        total = time.perf_counter() - begin
    finally:
        store.close()
    ordered = sorted(extra)
    return {
        "store": kind,
        "rows": groups * size,
        "group_rows": size,
        "groups": groups,
        "groups_per_run": groups_per_run,
        "booked": ledger.count("booking"),
        "sends": ledger.count("send"),
        "total_s": round(total, 2),
        "target_s": round(gateway.seconds, 2),
        "extra_s": round(sum(extra), 2),
        "extra_ms_median": round(ordered[len(ordered) // 2] * 1000, 2),
        "extra_ms_p99": round(ordered[int(len(ordered) * 0.99)] * 1000, 2),
        "extra_us_per_row": round(sum(extra) / (groups * size) * 1e6, 2),
        "last_group_ms": round(extra[-1] * 1000, 2),
    }


def main(argv: list[str]) -> int:
    # Sample: Run with --rows 1000000 --store sqlite. Get one JSON line with the extra time.
    top = argparse.ArgumentParser()
    top.add_argument("--rows", type=int, default=1_000_000)
    top.add_argument("--size", type=int, default=500)
    top.add_argument("--groups-per-run", type=int, default=20)
    top.add_argument("--store", choices=["sqlite", "postgres"], default="sqlite")
    top.add_argument("--base", type=Path)
    args = top.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="agc-group-", dir=args.base) as name:
        print(
            json.dumps(measure(args.store, args.rows, args.size, args.groups_per_run, Path(name)))
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
