import functools
import inspect
import json
import threading
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any, ParamSpec

from agencovery.adapters.numbers import decode_floats, encode_floats
from agencovery.engine.checkpoint import Checkpointer, CheckpointPolicy
from agencovery.engine.effects import EffectResult
from agencovery.engine.recovery import RecoveryResult, recover
from agencovery.engine.unknown import UnknownPolicy
from agencovery.model import (
    AgencoveryError,
    CheckpointRecord,
    EffectClass,
    ErrorCode,
    EventKind,
    RunState,
    digest_of,
)
from agencovery.ports import Reconciler, RunStore, Snapshotter
from agencovery.redact.rules import RuleRedactor, SecretRef

P = ParamSpec("P")
STEP_ARGUMENT = "_step"
REDACTOR_NOTE = "adapter.redactor"


def _plain(value: Any) -> Any:
    # Sample: A request holds SecretRef("broker-key"). The log holds "secretref:broker-key".
    if isinstance(value, SecretRef):
        return str(value)
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def fingerprint_of(redactor: Any) -> str:
    # Sample: A RuleRedactor gives its settings digest. A custom redactor gives its class name.
    found = getattr(redactor, "fingerprint", None)
    if callable(found):
        return str(found())
    return digest_of(type(redactor).__qualname__)


class Session:
    def __init__(
        self,
        result: RecoveryResult,
        *,
        snapshotter: Snapshotter | None = None,
        workspace: Path | None = None,
        policy: CheckpointPolicy | None = None,
        redactor: Any = None,
    ) -> None:
        # Sample: Wrap the recovery of R-TRADE-0042. Run lot-1 and lot-2 as decorated functions.
        if result.runner is None:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "run has no runner")
        self.result = result
        self.runner = result.runner
        self.checkpointer = Checkpointer(self.runner, snapshotter, workspace, policy)
        self._owner = threading.get_ident()
        self.redactor = redactor if redactor is not None else RuleRedactor()
        self._noted = False
        self._noted_kinds: set[str] = set()
        self._note_lock = threading.Lock()

    def __enter__(self) -> "Session":
        self.result.lease.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.result.lease.stop()

    @property
    def run_id(self) -> str:
        return self.result.run.run_id

    def _check_redactor(self) -> None:
        # Sample: W1 wrote F1. W2 has F2. W2 raises BAD_ARGUMENT before a call.
        if self._noted:
            return
        with self._note_lock:
            if self._noted:
                return
            lease = self.result.lease
            mine = fingerprint_of(self.redactor)
            events = lease.call(lease.store.read_events, lease.run_id, tenant=lease.tenant)
            seen = [
                e.body.get("body", {}).get("fingerprint")
                for e in events
                if e.kind == EventKind.NOTE and e.body.get("app_kind") == REDACTOR_NOTE
            ]
            if any(other != mine for other in seen):
                self._note_once(lease, "adapter.redactor_mismatch", {"fingerprint": mine})
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "redactor")
            if not seen:
                lease.call(
                    lease.store.append_note,
                    lease.run_id,
                    lease.generation,
                    tenant=lease.tenant,
                    app_kind=REDACTOR_NOTE,
                    body={"fingerprint": mine},
                )
            self._noted = True

    def _note_once(
        self, lease: Any, app_kind: str, body: dict[str, Any], *, once: bool = True
    ) -> None:
        # Sample: A mismatch is found. The log gets one note. A second try adds no second note.
        if once and app_kind in self._noted_kinds:
            return
        self._noted_kinds.add(app_kind)
        lease.call(
            lease.store.append_note,
            lease.run_id,
            lease.generation,
            tenant=lease.tenant,
            app_kind=app_kind,
            body=body,
        )

    def _clean_result(self, result: dict[str, Any], late: list[AgencoveryError]) -> dict[str, Any]:
        # Sample: Refuse mode sees a token in the result. Store the redacted result. Raise after.
        try:
            clean, _ = self.redactor.redact(encode_floats(result))
        except AgencoveryError as error:
            fallback = getattr(self.redactor, "redacting", None)
            if error.code != ErrorCode.SECRET_FINDING or not callable(fallback):
                raise
            late.append(error)
            clean, _ = fallback().redact(encode_floats(result))
        return dict(clean)

    def restored_state(self) -> dict[str, Any] | None:
        # Sample: The run has checkpoint {"turn": 2}. Get {"turn": 2}. A new run gives None.
        raw = self.result.state_payload
        if raw is None:
            return None
        found = decode_floats(json.loads(raw))
        return found if isinstance(found, dict) else None

    def effect(
        self,
        safety_class: EffectClass,
        *,
        step: str | None = None,
        reserve_micro_usd: int = 0,
    ) -> Callable[[Callable[P, Any]], Callable[P, dict[str, Any]]]:
        # Sample: Decorate book_lot with EXTERNAL_IDEMPOTENT and step "lot-1". Call it twice.
        # Sample: The broker runs one time. The second call returns the stored result.
        def decorate(fn: Callable[P, Any]) -> Callable[P, dict[str, Any]]:
            takes_key = "effect_key" in inspect.signature(fn).parameters
            loose: Callable[..., Any] = fn

            @functools.wraps(fn)
            def wrapper(*args: P.args, **kwargs: P.kwargs) -> dict[str, Any]:
                name = kwargs.pop(STEP_ARGUMENT, step)
                if name is None and threading.get_ident() != self._owner:
                    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "step key needed")
                if takes_key and "effect_key" in kwargs:
                    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "effect_key is reserved")
                # Sample: Call book("lot-1", api_key="sk-live-X"). The log holds "[REDACTED]" only.
                self._check_redactor()
                request, _ = self.redactor.redact(
                    encode_floats(_plain({"args": list(args), "kwargs": dict(kwargs)}))
                )
                late: list[AgencoveryError] = []

                def call(effect_key: str) -> EffectResult:
                    extra = {"effect_key": effect_key} if takes_key else {}
                    out = loose(*args, **kwargs, **extra)
                    if isinstance(out, EffectResult):
                        clean = self._clean_result(out.result, late)
                        return EffectResult(clean, out.charge_micro_usd, out.usage)
                    if isinstance(out, dict):
                        return EffectResult(self._clean_result(out, late))
                    raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "effect result")

                recorded = self.runner.run_effect(
                    step=name,  # type: ignore[arg-type]
                    safety_class=safety_class,
                    request=request,
                    call=call,
                    reserve_micro_usd=reserve_micro_usd,
                )
                if late:
                    lease = self.result.lease
                    labels = {"labels": late[0].detail}
                    self._note_once(lease, "adapter.secret_finding", labels, once=False)
                    raise late[0]
                return dict(decode_floats(recorded.result or {}))

            return wrapper

        return decorate

    def checkpoint(self, state: dict[str, Any]) -> CheckpointRecord:
        # Sample: Checkpoint {"turn": 2} after lot-1. Get record C1. Later keys use segment C1.
        clean, _ = self.redactor.redact(encode_floats(_plain(state)))
        return self.checkpointer.take(clean)

    def checkpoint_if_due(self, state: dict[str, Any]) -> CheckpointRecord | None:
        # Sample: After a booking the policy says due. Take C1. After a read return None.
        return self.checkpoint(state) if self.checkpointer.due() else None

    def end(self, state: RunState = RunState.SUCCEEDED, code: ErrorCode | None = None) -> None:
        # Sample: End R-TRADE-0042 as SUCCEEDED. The log has one end event. The lease stops.
        lease = self.result.lease
        lease.call(
            lease.store.end,
            lease.run_id,
            lease.generation,
            tenant=lease.tenant,
            state=state,
            code=code,
        )


def open_session(
    store: RunStore,
    *,
    tenant: str,
    worker: str,
    code_revisions: list[str],
    workspace: Path | None = None,
    snapshotter: Snapshotter | None = None,
    policy: UnknownPolicy | None = None,
    reconciler: Reconciler | None = None,
    lease_seconds: int = 30,
    checkpoint_policy: CheckpointPolicy | None = None,
    redactor: Any = None,
    admission: Any = None,
) -> Session | None:
    # Sample: Worker W2 calls open_session. It claims R-TRADE-0042 and restores C1. Get a Session.
    # Sample: No run fits rev-a1. Get None. A run in NEEDS_REVIEW also gives None.
    found = recover(
        store,
        tenant=tenant,
        worker=worker,
        code_revisions=code_revisions,
        workspace=workspace,
        snapshotter=snapshotter,
        policy=policy,
        reconciler=reconciler,
        lease_seconds=lease_seconds,
        admission=admission,
    )
    if found is None or found.runner is None:
        if found is not None:
            found.lease.stop()
        return None
    return Session(
        found,
        snapshotter=snapshotter,
        workspace=workspace,
        policy=checkpoint_policy,
        redactor=redactor,
    )
