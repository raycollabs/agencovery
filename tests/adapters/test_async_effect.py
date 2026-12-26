import asyncio
import contextvars
import threading
import time
from typing import Any

import pytest

from agencovery.adapters import Session, async_effect, open_session
from agencovery.model import (
    AgencoveryError,
    EffectClass,
    EffectState,
    ErrorCode,
    Outcome,
    digest_of,
)
from agencovery.store.memory import MemoryStore

TENANT = "T-ACME"
TRADER: contextvars.ContextVar[str] = contextvars.ContextVar("trader", default="none")


def one_session() -> Session:
    # Sample: Make run R-TRADE-0042 for T-ACME. Open a session as W1.
    store = MemoryStore()
    store.create_run(
        tenant=TENANT,
        request_key="trade-0042",
        spec_digest=digest_of("S-TRADE-CASH"),
        pins={"model": "m-1"},
        code_revision="rev-a1",
        max_micro_usd=100_000,
        requester="U-ANA",
        principal="agent-trade",
    )
    session = open_session(store, tenant=TENANT, worker="W1", code_revisions=["rev-a1"])
    assert session is not None
    return session


def effects_of(session: Session) -> list[Any]:
    return session.result.lease.store.read_effects(session.run_id, tenant=TENANT)


class TestAsyncEffect:
    def test_result_is_recorded_and_reused(self) -> None:
        # Sample: Await book("lot-1") twice. The broker gets 1 call with a 64 character key.
        session = one_session()
        keys: list[str] = []

        @async_effect(session, EffectClass.EXTERNAL_UNSAFE, step="lot-1")
        async def book(lot: str, effect_key: str) -> dict[str, Any]:
            await asyncio.sleep(0)
            keys.append(effect_key)
            return {"lot": lot, "price": 23.45}

        async def run() -> list[dict[str, Any]]:
            return [await book("lot-1"), await book("lot-1")]

        assert asyncio.run(run()) == [{"lot": "lot-1", "price": 23.45}] * 2
        assert [len(key) for key in keys] == [64]

    def test_gather_runs_steps_at_the_same_time(self) -> None:
        # Sample: Start 40 lots. Each waits for the other 39. All 40 finish.
        session = one_session()
        count = 40

        async def run() -> list[dict[str, Any]]:
            arrived = asyncio.Event()
            waiting: list[str] = []

            @async_effect(session, EffectClass.EXTERNAL_IDEMPOTENT)
            async def book(lot: str) -> dict[str, Any]:
                waiting.append(lot)
                if len(waiting) == count:
                    arrived.set()
                await arrived.wait()
                return {"lot": lot}

            jobs = [book(f"lot-{n}", _step=f"lot-{n}") for n in range(count)]
            return await asyncio.wait_for(asyncio.gather(*jobs), timeout=30)

        assert [r["lot"] for r in asyncio.run(run())] == [f"lot-{n}" for n in range(count)]
        assert len(effects_of(session)) == count

    def test_cancel_leaves_an_unsafe_intent_open(self) -> None:
        # Sample: Send lot-1 and cancel. The cleanup ends first. The intent is open. No resend.
        session = one_session()
        log: list[str] = []

        async def run() -> None:
            sent = asyncio.Event()

            @async_effect(session, EffectClass.EXTERNAL_UNSAFE, step="lot-1")
            async def book(lot: str) -> dict[str, Any]:
                log.append(f"sent {lot}")
                sent.set()
                try:
                    await asyncio.sleep(60)
                finally:
                    await asyncio.sleep(0.01)
                    log.append("closed")
                return {"lot": lot}

            job = asyncio.create_task(book("lot-1"))
            await sent.wait()
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
            log.append("caller")
            with pytest.raises(AgencoveryError) as caught:
                await book("lot-1")
            assert caught.value.code == ErrorCode.EFFECT_OUTCOME_UNKNOWN

        asyncio.run(run())
        assert log == ["sent lot-1", "closed", "caller"]
        assert [e.state for e in effects_of(session)] == [EffectState.INTENT]

    def test_cancel_before_the_send_calls_nothing(self) -> None:
        # Sample: Cancel at the first await. The broker gets 0 calls. A repeat books lot-1 once.
        session = one_session()
        calls: list[str] = []

        async def run() -> dict[str, Any]:
            @async_effect(session, EffectClass.EXTERNAL_UNSAFE, step="lot-1")
            async def book(lot: str) -> dict[str, Any]:
                calls.append(lot)
                return {"lot": lot}

            job = asyncio.create_task(book("lot-1"))
            asyncio.get_running_loop().call_soon(job.cancel)
            with pytest.raises(asyncio.CancelledError):
                await job
            assert calls == []
            return await book("lot-1")

        assert asyncio.run(run()) == {"lot": "lot-1"}
        assert calls == ["lot-1"]

    def test_tool_error_reaches_the_caller(self) -> None:
        # Sample: The broker raises ValueError. The caller gets ValueError. The receipt is ERROR.
        session = one_session()

        @async_effect(session, EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")
        async def book() -> dict[str, Any]:
            raise ValueError("bad lot")

        with pytest.raises(ValueError, match="bad lot"):
            asyncio.run(book())
        assert [e.outcome for e in effects_of(session)] == [Outcome.ERROR]

    def test_step_and_coroutine_are_required(self) -> None:
        # Sample: Give no step. Get BAD_ARGUMENT and no intent. Decorate a plain function. Same.
        session = one_session()

        async def book() -> dict[str, Any]:
            return {}

        def plain() -> dict[str, Any]:
            return {}

        with pytest.raises(AgencoveryError, match="step key needed"):
            asyncio.run(async_effect(session, EffectClass.PURE_READ)(book)())
        with pytest.raises(AgencoveryError, match="coroutine function needed"):
            async_effect(session, EffectClass.PURE_READ, step="s")(plain)  # type: ignore[arg-type]
        assert effects_of(session) == []

    def test_context_variables_reach_the_tool(self) -> None:
        # Sample: Set trader U-ANA. The coroutine reads U-ANA.
        session = one_session()

        @async_effect(session, EffectClass.PURE_READ, step="who")
        async def who() -> dict[str, Any]:
            return {"trader": TRADER.get()}

        async def run() -> dict[str, Any]:
            TRADER.set("U-ANA")
            return await who()

        assert asyncio.run(run()) == {"trader": "U-ANA"}

    def test_same_step_at_the_same_time_sends_once(self) -> None:
        # Sample: Gather two payments with step "pay". The bank gets 1 call. One is refused.
        session = one_session()
        sent: list[int] = []

        @async_effect(session, EffectClass.EXTERNAL_UNSAFE, step="pay")
        async def pay() -> dict[str, Any]:
            sent.append(1)
            await asyncio.sleep(0.2)
            return {"paid": 54.04}

        async def run() -> list[Any]:
            return await asyncio.gather(pay(), pay(), return_exceptions=True)

        found = asyncio.run(run())
        refused = [r for r in found if isinstance(r, AgencoveryError)]
        assert [r.code for r in refused] == [ErrorCode.OPERATION_CONFLICT]
        assert sent == [1]

    def test_closed_loop_ends_the_thread(self) -> None:
        # Sample: Close the loop during a payment. The thread ends. The intent stays open.
        session = one_session()

        @async_effect(session, EffectClass.EXTERNAL_UNSAFE, step="pay")
        async def pay() -> dict[str, Any]:
            loop.stop()
            await asyncio.sleep(60)
            return {}

        loop = asyncio.new_event_loop()
        job = loop.create_task(pay())
        loop.run_forever()
        loop.close()
        deadline = time.monotonic() + 10
        name = f"effect-{session.run_id}"
        while any(t.name == name for t in threading.enumerate()):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert not job.done()
        assert [e.state for e in effects_of(session)] == [EffectState.INTENT]
