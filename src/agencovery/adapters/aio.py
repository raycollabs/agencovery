import asyncio
import contextlib
import contextvars
import functools
import inspect
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, wait
from typing import Any

from agencovery.adapters.generic import STEP_ARGUMENT, Session
from agencovery.model import AgencoveryError, DefiniteFailure, EffectClass, ErrorCode

AsyncTool = Callable[..., Awaitable[dict[str, Any]]]


class _Call:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.cancelled = False
        self.started = False
        self.task: asyncio.Task[Any] | None = None

    def send(self, fn: Callable[..., Any], args: Any, kwargs: Any) -> Any:
        # Sample: The engine thread asks for a booking. The event loop runs it. Get its result.
        out: Future[Any] = Future()
        self.loop.call_soon_threadsafe(self._launch, out, fn, args, kwargs)
        # Sample: The loop closes and the booking never ends. Stop after 1 s. The intent stays open.
        while not out.done():
            wait([out], timeout=1)
            if not out.done() and self.loop.is_closed():
                raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, "event loop closed")
        return out.result()

    def _launch(self, out: Future[Any], fn: Callable[..., Any], args: Any, kwargs: Any) -> None:
        # Sample: Cancel before the send. Raise DefiniteFailure. The broker gets no call.
        if self.cancelled:
            out.set_exception(DefiniteFailure("cancelled before the call"))
            return
        self.task = self.loop.create_task(self._body(fn, args, kwargs))
        self.task.add_done_callback(functools.partial(self._copy, out))

    async def _body(self, fn: Callable[..., Any], args: Any, kwargs: Any) -> Any:
        self.started = True
        return await fn(*args, **kwargs)

    def _copy(self, out: Future[Any], task: asyncio.Task[Any]) -> None:
        # Sample: Cancel during a booking. Give DISPATCH_CANCELLED. An unsafe intent stays open.
        # Sample: Cancel before the first line of the tool. Give DefiniteFailure. Allow a retry.
        if task.cancelled() and not self.started:
            out.set_exception(DefiniteFailure("cancelled before the call"))
            return
        if task.cancelled():
            out.set_exception(AgencoveryError(ErrorCode.DISPATCH_CANCELLED, "async effect"))
            return
        error = task.exception()
        if error is not None:
            out.set_exception(error)
        else:
            out.set_result(task.result())

    def cancel(self) -> None:
        # Sample: Cancel the caller two times. The booking gets one cancel request.
        if not self.cancelled and self.task is not None:
            self.task.cancel()
        self.cancelled = True


def async_effect(
    session: Session,
    safety_class: EffectClass,
    *,
    step: str | None = None,
    reserve_micro_usd: int = 0,
) -> Callable[[Callable[..., Awaitable[Any]]], AsyncTool]:
    # Sample: Decorate async book(lot) with step "lot-1". Await it twice. The broker runs once.
    # Sample: Give no step. Raise BAD_ARGUMENT before the intent.
    def decorate(fn: Callable[..., Awaitable[Any]]) -> AsyncTool:
        if not inspect.iscoroutinefunction(fn):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "coroutine function needed")

        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get(STEP_ARGUMENT, step) is None:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "step key needed")
            loop = asyncio.get_running_loop()
            state = _Call(loop)
            done: asyncio.Future[dict[str, Any]] = loop.create_future()

            @functools.wraps(fn)
            def call(*inner: Any, **named: Any) -> Any:
                return state.send(fn, inner, named)

            guarded = session.effect(safety_class, step=step, reserve_micro_usd=reserve_micro_usd)(
                call
            )

            def finish(result: dict[str, Any] | None, error: BaseException | None) -> None:
                if done.cancelled():
                    return
                if error is not None:
                    done.set_exception(error)
                else:
                    done.set_result(result or {})

            def work() -> None:
                result: dict[str, Any] | None = None
                failure: BaseException | None = None
                try:
                    result = guarded(*args, **kwargs)
                except BaseException as error:
                    failure = error
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(finish, result, failure)

            context = contextvars.copy_context()
            name = f"effect-{session.run_id}"
            threading.Thread(target=context.run, args=(work,), name=name, daemon=True).start()
            interrupted: asyncio.CancelledError | None = None
            # Sample: Cancel the caller. Wait for the engine to stop. Then raise CancelledError.
            while not done.done():
                try:
                    await asyncio.shield(done)
                except asyncio.CancelledError as error:
                    interrupted = error
                    state.cancel()
                except GeneratorExit:
                    with contextlib.suppress(RuntimeError):
                        state.cancel()
                    raise
                except BaseException:
                    break
            if interrupted is not None:
                done.exception()
                raise interrupted
            return done.result()

        return wrapper

    return decorate
