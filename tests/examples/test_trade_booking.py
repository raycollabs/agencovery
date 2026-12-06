import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bench.fake_broker import FakeBroker
from bench.scripted_model import ScriptedModel
from examples.trade_booking.agent import CODE_REVISION, REPLIES, SPEC, TENANT, run_trade_booking

from agencovery.adapters import Session, open_session
from agencovery.blob.filesystem import FilesystemBlobStore
from agencovery.model import RunState, digest_of
from agencovery.snapshot.tar import TarSnapshotter
from agencovery.store.memory import MemoryStore


class Clock:
    def __init__(self) -> None:
        # Sample: Start at 2026-12-04 10:00:00 UTC. Advance 4 s. Read 10:00:04.
        self.now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Killed(BaseException):
    pass


class Setup:
    def __init__(self, root: Path) -> None:
        # Sample: Make a store, a broker with keys, a blob folder and a run for S-TRADE-CASH.
        self.root = root
        self.clock = Clock()
        self.store = MemoryStore(clock=self.clock)
        self.broker = FakeBroker(root / "broker.db", keys_supported=True)
        self.snap = TarSnapshotter(FilesystemBlobStore(root / "blobs"))
        self.model = ScriptedModel(REPLIES, seed=7, profile="fixed")
        self.run_id = self.store.create_run(
            tenant=TENANT,
            request_key="trade-0042",
            spec_digest=digest_of(SPEC),
            pins={"model": "scripted"},
            code_revision=CODE_REVISION,
            max_micro_usd=100_000,
            requester="U-ANA",
            principal="agent-trade",
        )

    def claim(self, worker: str) -> Session:
        # Sample: Claim R-TRADE-0042 as W2 with 3 s lease. The workspace is a folder for W2.
        session = open_session(
            self.store,
            tenant=TENANT,
            worker=worker,
            code_revisions=[CODE_REVISION],
            workspace=self.root / f"ws-{worker}",
            snapshotter=self.snap,
            lease_seconds=3,
        )
        assert session is not None
        return session

    def ledger(self) -> list[str]:
        # Sample: Book lot-1 and lot-2. Get 2 lot names from the broker.
        con = self.broker._connect()
        try:
            return [r[0] for r in con.execute("SELECT lot FROM booking ORDER BY id")]
        finally:
            con.close()


def test_agent_books_two_lots_and_ends_succeeded(tmp_path: Path) -> None:
    # Sample: One worker runs the agent. The ledger holds lot-1 and lot-2. The run is SUCCEEDED.
    env = Setup(tmp_path)
    run_trade_booking(env.claim("W1"), env.broker, env.model, tmp_path / "ws-W1")
    assert env.ledger() == ["lot-1", "lot-2"]
    assert env.store.get_run(env.run_id, tenant=TENANT).state == RunState.SUCCEEDED


def test_crash_after_booking_and_before_receipt_books_each_lot_once(tmp_path: Path) -> None:
    # Sample: W1 dies after the broker booking of lot-1. W2 books lot-1 again and lot-2. 2 rows.
    env = Setup(tmp_path)

    def die(lot: str) -> None:
        if lot == "lot-1":
            raise Killed()

    with contextlib.suppress(Killed):
        run_trade_booking(env.claim("W1"), env.broker, env.model, tmp_path / "ws-W1", die)
    assert env.ledger() == ["lot-1"]
    env.clock.now += timedelta(seconds=4)
    run_trade_booking(env.claim("W2"), env.broker, env.model, tmp_path / "ws-W2")
    assert env.ledger() == ["lot-1", "lot-2"]
    assert env.store.get_run(env.run_id, tenant=TENANT).state == RunState.SUCCEEDED


def test_second_worker_restores_the_workspace_of_the_checkpoint(tmp_path: Path) -> None:
    # Sample: W1 dies after lot-1. W2 has the file booking.md with "DESIGN accepted" from C1.
    env = Setup(tmp_path)

    def die(lot: str) -> None:
        raise Killed()

    with contextlib.suppress(Killed):
        run_trade_booking(env.claim("W1"), env.broker, env.model, tmp_path / "ws-W1", die)
    env.clock.now += timedelta(seconds=4)
    second = env.claim("W2")
    assert "DESIGN accepted" in (tmp_path / "ws-W2" / "booking.md").read_text(encoding="utf-8")
    second.end()


def test_retry_of_lot_1_uses_the_same_effect_key(tmp_path: Path) -> None:
    # Sample: W1 and W2 book lot-1. The log holds 2 attempts for one key. The ledger holds 1 row.
    env = Setup(tmp_path)

    def die(lot: str) -> None:
        if lot == "lot-1":
            raise Killed()

    with contextlib.suppress(Killed):
        run_trade_booking(env.claim("W1"), env.broker, env.model, tmp_path / "ws-W1", die)
    env.clock.now += timedelta(seconds=4)
    run_trade_booking(env.claim("W2"), env.broker, env.model, tmp_path / "ws-W2")
    booking = [
        r
        for r in env.store.read_effects(env.run_id, tenant=TENANT)
        if r.safety_class.value == "EXTERNAL_IDEMPOTENT"
    ]
    lot_1 = [r for r in booking if r.attempt == 2]
    assert len(lot_1) == 1
    assert len({r.effect_key for r in booking if r.effect_key == lot_1[0].effect_key}) == 1
    assert env.ledger().count("lot-1") == 1
