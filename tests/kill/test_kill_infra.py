from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from helpers import CODE, in_child, read_clock, read_run

from agencovery.model import AgencoveryError, RunState, digest_of
from agencovery.testing.clock import BASE, FileClock
from agencovery.testing.faults import (
    FaultPlan,
    FaultPoint,
    FaultStore,
    Trigger,
)
from agencovery.testing.remote import StoreHost


class ClockTests:
    def test_clock_starts_at_the_fixed_base(self, tmp_path: Path) -> None:
        # Sample: Make a clock. Read it. Get 2026-12-04 10:00:00 UTC. A second read gives the same.
        clock = FileClock(tmp_path / "clock.txt")
        assert clock() == datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC) == BASE
        assert clock() == clock()

    def test_advance_is_seen_by_a_second_process(self, tmp_path: Path) -> None:
        # Sample: Advance 3 s. A spawned process reads 10:00:03. No real time passes.
        clock = FileClock(tmp_path / "clock.txt")
        clock.advance(3)
        assert in_child(read_clock, str(tmp_path / "clock.txt")) == "2026-12-04T10:00:03+00:00"

    def test_advance_adds_up(self, tmp_path: Path) -> None:
        # Sample: Advance 3 s two times. The clock reads 10:00:06.
        clock = FileClock(tmp_path / "clock.txt")
        clock.advance(3)
        clock.advance(3)
        assert clock().second == 6


class RemoteStoreTests:
    def test_error_code_crosses_the_process_border(self, tmp_path: Path) -> None:
        # Sample: Read run R-NONE of T-ACME from the host. Get AgencoveryError RUN_NOT_FOUND.
        with StoreHost() as host:
            store = host.open("memory-t1", str(tmp_path / "clock.txt"))
            with pytest.raises(AgencoveryError) as caught:
                store.get_run("R-NONE", tenant="T-ACME")
        assert caught.value.code == CODE

    def test_second_process_sees_the_run_of_the_first(self, tmp_path: Path) -> None:
        # Sample: Create R-TRADE-0042 in the parent. A spawned process reads it and reports PENDING.
        with StoreHost() as host:
            store = host.open("memory-t2", str(tmp_path / "clock.txt"))
            run_id = store.create_run(
                tenant="T-ACME",
                request_key="B-77",
                spec_digest=digest_of("S-TRADE-CASH"),
                pins={"model": "deepseek-flash"},
                code_revision="rev-a1",
                max_micro_usd=100_000,
                requester="U-ANA",
                principal="A-BOOKER",
            )
            seen = in_child(read_run, host.address, host.authkey, "memory-t2", run_id)
        assert seen == RunState.PENDING.value


class FaultTests:
    def test_trigger_with_no_plan_only_counts(self, tmp_path: Path) -> None:
        # Sample: Reach BEFORE_INTENT 3 times with no plan. The count is 3. No marker exists.
        trigger = Trigger(None, tmp_path / "marker")
        for _ in range(3):
            trigger.hit(FaultPoint.BEFORE_INTENT)
        assert trigger.counts == {FaultPoint.BEFORE_INTENT: 3}
        assert not (tmp_path / "marker").exists()

    def test_store_wrapper_reaches_points_in_order(self, tmp_path: Path) -> None:
        # Sample: Call write_intent then write_receipt. Reach 3 points in the right order.
        seen: list[str] = []

        class Inner:
            def write_intent(self, *args: Any, **kwargs: Any) -> None:
                seen.append("store.write_intent")

            def write_receipt(self, *args: Any, **kwargs: Any) -> None:
                seen.append("store.write_receipt")

        trigger = Trigger(None, tmp_path / "marker")
        wrapped = FaultStore(Inner(), trigger)
        wrapped.write_intent()
        wrapped.write_receipt()
        assert seen == ["store.write_intent", "store.write_receipt"]
        assert trigger.counts == {
            FaultPoint.BEFORE_INTENT: 1,
            FaultPoint.AFTER_INTENT: 1,
            FaultPoint.AFTER_RECEIPT: 1,
        }

    def test_plan_names_all_nine_points(self) -> None:
        # Sample: List the fault points. Get the 9 names of plan 6.5 item 4.
        assert len(list(FaultPoint)) == 9
        assert FaultPlan(FaultPoint.DURING_RESTORE).hit == 0


class HostKeyTests:
    def test_each_host_has_its_own_key_and_refuses_a_wrong_key(self) -> None:
        # Sample: Start two hosts. Keys differ. The key of host 2 fails on host 1.
        from agencovery.testing.remote import connect

        with StoreHost() as first, StoreHost() as second:
            assert len(first.authkey) == 32
            assert first.authkey != second.authkey
            with pytest.raises(Exception, match=r"(?i)digest|authentication"):
                connect(first.address, "memory-key", second.authkey)
