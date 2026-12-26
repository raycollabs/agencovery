import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agencovery.adapters import Session, open_session
from agencovery.engine.guard import StepGuard
from agencovery.model import AgencoveryError, EffectClass, ErrorCode, digest_of
from agencovery.store.sqlite import SqliteStore


def session_on(path: Path) -> Session:
    # Sample: Make run R-PAY-1 in a SQLite file. Open a session as W1.
    store = SqliteStore(str(path))
    store.create_run(
        tenant="T-ACME",
        request_key="pay-1",
        spec_digest=digest_of("S-PAY"),
        pins={},
        code_revision="rev-a1",
        max_micro_usd=1000,
        requester="U-ANA",
        principal="agent-pay",
    )
    session = open_session(store, tenant="T-ACME", worker="W1", code_revisions=["rev-a1"])
    assert session is not None
    session.effect(EffectClass.PURE_READ, step="warm")(lambda: {})()
    return session


class TestStepGuard:
    def test_two_threads_send_one_payment(self, tmp_path: Path) -> None:
        # Sample: Two threads pay 54.04 with step "pay". The bank gets 1 call. One thread fails.
        for turn in range(10):
            session = session_on(tmp_path / f"{turn}.db")
            sent: list[int] = []
            start = threading.Barrier(2)

            def pay(sent: list[int] = sent) -> dict[str, Any]:
                sent.append(1)
                time.sleep(0.05)
                return {"paid": 54.04}

            run = session.effect(EffectClass.EXTERNAL_UNSAFE, step="pay")(pay)

            def work(start: threading.Barrier = start, run: Any = run) -> Any:
                start.wait()
                try:
                    return run()
                except AgencoveryError as error:
                    return error.code

            with ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(work) for _ in range(2)]
                results = [job.result() for job in jobs]
            assert len(sent) == 1
            assert {"paid": 54.04} in results
            assert all(r in ({"paid": 54.04}, ErrorCode.OPERATION_CONFLICT) for r in results)
            session.result.lease.store.close()  # type: ignore[attr-defined]

    def test_checkpoint_is_refused_while_a_step_runs(self, tmp_path: Path) -> None:
        # Sample: Pay runs. Checkpoint raises OPEN_INTENT. Pay ends. Pay again. The bank has 1 call.
        session = session_on(tmp_path / "one.db")
        sent: list[int] = []
        inside, leave = threading.Event(), threading.Event()

        def pay() -> dict[str, Any]:
            sent.append(1)
            inside.set()
            assert leave.wait(10)
            return {"paid": 54}

        run = session.effect(EffectClass.EXTERNAL_UNSAFE, step="pay")(pay)
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(run)
            assert inside.wait(10)
            with pytest.raises(AgencoveryError) as caught:
                session.checkpoint({"turn": 1})
            leave.set()
            assert job.result() == run() == {"paid": 54}
        assert caught.value.code == ErrorCode.OPEN_INTENT
        assert sent == [1]

    def test_step_waits_for_a_checkpoint(self) -> None:
        # Sample: A checkpoint runs. Another thread starts "pay". It enters after the checkpoint.
        guard = StepGuard()
        order: list[str] = []

        def enter() -> None:
            with guard.step("pay"):
                order.append("pay")

        with ThreadPoolExecutor(1) as pool:
            with guard.pause():
                job = pool.submit(enter)
                time.sleep(0.05)
                order.append("checkpoint")
                with pytest.raises(AgencoveryError), guard.step("inside"):
                    pass
            job.result(10)
        assert order == ["checkpoint", "pay"]
