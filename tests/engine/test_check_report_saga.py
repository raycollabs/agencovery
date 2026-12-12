import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agencovery.adapters import Session, open_session
from agencovery.cli import commands
from agencovery.engine import check
from agencovery.engine.check import CheckLimits
from agencovery.engine.report import build_report
from agencovery.engine.saga import Saga, SagaStep
from agencovery.engine.status import RunStatus, describe_run
from agencovery.engine.unknown import resolve_review
from agencovery.model import Decision, EffectClass, ErrorCode, digest_of, effect_key_for
from agencovery.store.memory import MemoryStore

TENANT = "T-ACME"
REV = "rev-eod-01"


def status(health: str, revision: str = "rev-eod-01") -> RunStatus:
    # Sample: Make a status row with the given health for revision rev-eod-01.
    return RunStatus("R-1", TENANT, revision, "RUNNING", health, 1, 0, "NOTE", 3, None, 0, 0)


class TestCheck:
    def test_ok_when_no_crashed(self) -> None:
        # Sample: 10 DONE runs. Get level 0 and name OK.
        result = check.check_runs([status("DONE")] * 10, CheckLimits())
        assert (result.level, result.name, result.problems) == (0, "OK", [])

    def test_alert_when_crashed_over_limit(self) -> None:
        # Sample: 8 DONE and 2 CRASHED with limit 0. Get level 2 and one problem line.
        result = check.check_runs([status("DONE")] * 8 + [status("CRASHED")] * 2, CheckLimits())
        assert result.level == 2
        assert result.problems == ["CRASHED 2 is over the limit 0"]
        assert check.check_runs([status("CRASHED")] * 2, CheckLimits(max_crashed=2)).level == 0

    def test_warning_for_review(self) -> None:
        # Sample: 1 NEEDS_REVIEW with limit 0. Get level 1 and name WARNING.
        result = check.check_runs([status("NEEDS_REVIEW")], CheckLimits())
        assert (result.level, result.name) == (1, "WARNING")

    def test_prometheus_text(self) -> None:
        # Sample: 2 CRASHED in batch eod. Get the metric line with the value 2 and level 2.
        result = check.check_runs([status("CRASHED")] * 2, CheckLimits())
        text = check.as_prometheus(result, "eod")
        assert 'agencovery_runs{batch="eod",health="CRASHED"} 2' in text
        assert 'agencovery_check_level{batch="eod"} 2' in text

    def test_batch_prefix_filters(self) -> None:
        # Sample: Prefix rev-eod-. Runs rev-eod-01 and rev-px-01 give only rev-eod-01.
        items = [status("DONE"), status("CRASHED", "rev-px-01")]
        assert [i.code_revision for i in check.select_batch(items, "rev-eod-")] == ["rev-eod-01"]

    def test_on_alert_command_runs(self, tmp_path: Path) -> None:
        # Sample: ALERT with 2 CRASHED. The alert command writes "ALERT 2" to a file.
        target = tmp_path / "alert.txt"
        code = (
            f"import pathlib; pathlib.Path(r'{target.as_posix()}')"
            ".write_text('{level} {crashed}')"
        )
        template = f'"{sys.executable}" -c "{code}"'
        result = check.check_runs([status("CRASHED")] * 2, CheckLimits())
        check.run_alert(template, result, None)
        assert target.read_text() == "ALERT 2"
        target.unlink()
        check.run_alert(template, check.check_runs([status("DONE")], CheckLimits()), None)
        assert not target.exists()


class Clock:
    def __init__(self) -> None:
        # Sample: Start at 2026-12-12 10:00:00 UTC.
        self.now = datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def make_run(store: MemoryStore) -> str:
    # Sample: Make run R for T-ACME with revision rev-eod-01.
    return store.create_run(
        tenant=TENANT,
        request_key="eod-1",
        spec_digest=digest_of("S-EOD"),
        pins={"model": "m-1"},
        code_revision=REV,
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="A-BOOKER",
    )


class TestReport:
    def test_report_lists_review_and_actor(self) -> None:
        # Sample: One run waits for review. O-7 resolves it with STOP. The report names O-7.
        store = MemoryStore(clock=Clock())
        run_id = make_run(store)
        open_session(store, tenant=TENANT, worker="W1", code_revisions=[REV])
        effect = effect_key_for(run_id, 0, "mail-1")
        store.write_intent(
            run_id,
            1,
            tenant=TENANT,
            effect_key=effect,
            attempt=1,
            safety_class=EffectClass.EXTERNAL_UNSAFE,
            request_digest=digest_of({"m": 1}),
            request_payload_digest=None,
            reserve_micro_usd=0,
        )
        store.mark_review(
            run_id, 1, tenant=TENANT, effect_key=effect, code=ErrorCode.EFFECT_OUTCOME_UNKNOWN
        )
        resolve_review(
            store,
            tenant=TENANT,
            run_id=run_id,
            effect_key=effect,
            decision=Decision.STOP,
            actor="O-7",
        )
        now = datetime(2026, 12, 12, 10, 5, tzinfo=UTC)
        item = describe_run(store, TENANT, run_id, now)
        body = build_report(store, [item], "rev-eod-", now.isoformat())
        assert body["runs"] == 1
        assert body["lines"][0]["resolved_by"] == ["O-7"]
        assert body["counts"] == {"STOPPED": 1}


class Ledger:
    def __init__(self) -> None:
        # Sample: Start empty. Each call adds one row with its name.
        self.rows: list[str] = []

    def make(self, name: str) -> Any:
        def call() -> dict[str, Any]:
            self.rows.append(name)
            return {"n": len(self.rows)}

        return call


def open_one() -> tuple[Session, MemoryStore, Clock]:
    clock = Clock()
    store = MemoryStore(clock=clock)
    make_run(store)
    session = open_session(store, tenant=TENANT, worker="W1", code_revisions=[REV])
    assert session is not None
    return session, store, clock


def saga_of(session: Session, ledger: Ledger, fail_at: str | None) -> Saga:
    # Sample: Steps book, reserve, confirm. The step named fail_at raises ValueError.
    def boom() -> dict[str, Any]:
        raise ValueError("cash limit")

    saga = Saga(session)
    for name in ("book", "reserve", "confirm"):
        action = boom if name == fail_at else ledger.make(f"do-{name}")
        saga.add(SagaStep(name, action, ledger.make(f"undo-{name}")))
    return saga


class TestSaga:
    def test_all_steps_done(self) -> None:
        # Sample: 3 steps all pass. The ledger has 3 do rows and no undo row.
        session, _, _ = open_one()
        ledger = Ledger()
        result = saga_of(session, ledger, None).run()
        assert result.failed is None and result.done == ["book", "reserve", "confirm"]
        assert ledger.rows == ["do-book", "do-reserve", "do-confirm"]

    def test_failure_undoes_in_reverse(self) -> None:
        # Sample: Step reserve fails. The undo of book runs. Get failed "reserve".
        session, _, _ = open_one()
        ledger = Ledger()
        result = saga_of(session, ledger, "reserve").run()
        assert (result.failed, result.undone) == ("reserve", ["book"])
        assert ledger.rows == ["do-book", "undo-book"]

    def test_third_step_failure_undoes_two_in_reverse(self) -> None:
        # Sample: Step confirm fails. Undo reserve first, then book.
        session, _, _ = open_one()
        ledger = Ledger()
        result = saga_of(session, ledger, "confirm").run()
        assert result.undone == ["reserve", "book"]
        assert ledger.rows[-2:] == ["undo-reserve", "undo-book"]

    def test_crash_during_undo_resumes(self) -> None:
        # Sample: Worker W1 stops after undo-reserve. W2 claims. Undo book runs once. No repeat.
        session, store, clock = open_one()
        ledger = Ledger()
        steps_run = {"count": 0}

        def stop_after_first_undo() -> dict[str, Any]:
            steps_run["count"] += 1
            if steps_run["count"] == 1:
                raise KeyboardInterrupt
            row: dict[str, Any] = ledger.make("undo-book")()
            return row

        def boom() -> dict[str, Any]:
            raise ValueError("cash limit")

        saga = Saga(session)
        saga.add(SagaStep("book", ledger.make("do-book"), stop_after_first_undo))
        saga.add(SagaStep("reserve", boom, ledger.make("undo-reserve")))
        with pytest.raises(KeyboardInterrupt):
            saga.run()
        clock.advance(120)
        second = open_session(store, tenant=TENANT, worker="W2", code_revisions=[REV])
        assert second is not None
        again = Saga(second)
        again.add(SagaStep("book", ledger.make("do-book"), stop_after_first_undo))
        again.add(SagaStep("reserve", boom, ledger.make("undo-reserve")))
        result = again.run()
        assert result.undone == ["book"]
        assert ledger.rows.count("do-book") == 1
        assert ledger.rows.count("undo-book") == 1


def test_check_command_exit_code(tmp_path: Path) -> None:
    # Sample: A SQLite store has one PENDING run. Check gives exit 0 and prints one OK line.
    from agencovery.store.sqlite import SqliteStore

    store = SqliteStore(str(tmp_path / "agc.db"))
    make_run(store)
    lines: list[str] = []
    code = commands.run_check(store, TENANT, None, CheckLimits(), "text", None, lines.append)
    store.close()
    assert code == 0 and lines[0].startswith("OK batch=all")
