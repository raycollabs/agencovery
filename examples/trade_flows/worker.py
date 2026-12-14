import argparse
import sys
import time
import uuid
from pathlib import Path

import psycopg
from bench.fake_broker import FakeBroker

from agencovery.adapters import open_session
from agencovery.model import RunState, digest_of
from agencovery.store.sqlite import SqliteStore
from examples.trade_flows.db import LEASE_SECONDS, REV_KAFKA, REV_OUTBOX, TENANT, connect
from examples.trade_flows.sources import KafkaSource, OutboxSource
from examples.trade_flows.workflow import book_trade, make_hook

CLAIM_WAIT_SECONDS = 30.0
IDLE_LIMIT_SECONDS = 20.0


def create_run(store: SqliteStore, flow: str, trade_id: str, revision: str) -> str:
    # Sample: Flow kafka, trade K-005. Get the run "kafka:K-005". A repeat gives the same run.
    return store.create_run(
        tenant=TENANT,
        request_key=f"{flow}:{trade_id}",
        spec_digest=digest_of("S-TRADE-BOOK"),
        pins={"model": "none"},
        code_revision=revision,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal=f"agent-{flow}",
    )


def handle_with_agencovery(
    store: SqliteStore,
    con: psycopg.Connection,
    broker: FakeBroker,
    args: argparse.Namespace,
    revision: str,
    trade_id: str,
) -> None:
    # Sample: Message K-005 arrives. A claim can give the run of K-012. Book K-012. Then repeat.
    run_id = create_run(store, args.flow, trade_id, revision)
    hook = make_hook(args.root, args.die)
    deadline = time.monotonic() + CLAIM_WAIT_SECONDS
    while time.monotonic() < deadline:
        if store.get_run(run_id, tenant=TENANT).state == RunState.SUCCEEDED:
            hook(trade_id, "before-ack")
            return
        session = open_session(
            store,
            tenant=TENANT,
            worker=args.worker,
            code_revisions=[revision],
            lease_seconds=LEASE_SECONDS,
        )
        if session is None:
            time.sleep(0.3)
            continue
        with session:
            claimed_trade = session.result.run.request_key.split(":", 1)[1]
            book_trade(session, con, broker, claimed_trade, hook)
    raise TimeoutError(f"no claim for {trade_id}")


def handle_naive(
    con: psycopg.Connection, broker: FakeBroker, args: argparse.Namespace, trade_id: str
) -> None:
    # Sample: Book K-005 with a new random key each time. A redelivery books it a second time.
    hook = make_hook(args.root, args.die)
    broker.book(key=uuid.uuid4().hex, lot=trade_id, shares=100, tenant=TENANT)
    hook(trade_id, "after-book")
    con.execute("UPDATE trade SET status = 'BOOKED' WHERE id = %s", (trade_id,))
    hook(trade_id, "before-ack")


def main(argv: list[str]) -> int:
    # Sample: Start worker W-K1 with --die K-005:after-book. It books, writes a marker, waits.
    top = argparse.ArgumentParser()
    top.add_argument("--root", type=Path, required=True)
    top.add_argument("--dsn", required=True)
    top.add_argument("--schema", required=True)
    top.add_argument("--flow", choices=["kafka", "outbox"], required=True)
    top.add_argument("--worker", required=True)
    top.add_argument("--die")
    top.add_argument("--naive", action="store_true")
    args = top.parse_args(argv)
    con = connect(args.dsn, args.schema)
    source = KafkaSource(con) if args.flow == "kafka" else OutboxSource(con, LEASE_SECONDS)
    revision = REV_KAFKA if args.flow == "kafka" else REV_OUTBOX
    store = SqliteStore(str(args.root / "agc.db"))
    broker = FakeBroker(
        args.root / ("naive.db" if args.naive else "broker.db"), keys_supported=not args.naive
    )
    idle_since = time.monotonic()
    while not source.finished() and time.monotonic() - idle_since < IDLE_LIMIT_SECONDS:
        trade_id = source.next_trade()
        if trade_id is None:
            time.sleep(0.3)
            continue
        idle_since = time.monotonic()
        if args.naive:
            handle_naive(con, broker, args, trade_id)
        else:
            handle_with_agencovery(store, con, broker, args, revision, trade_id)
        source.ack(trade_id)
    store.close()
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
