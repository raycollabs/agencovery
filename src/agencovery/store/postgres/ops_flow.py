from typing import Any

from agencovery.model import (
    END_STATES,
    AgencoveryError,
    CheckpointRecord,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    RunState,
    canonical_json,
    check_transition,
    digest_of,
    segment_root,
)
from agencovery.model.events import APP_KIND_MAX_CHARS, ENGINE_KINDS, NOTE_MAX_BYTES
from agencovery.store.memory import _body, _coerce, _digest, _generation, _name, _text
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import (
    append_event,
    build_event,
    commit_event,
    fence,
    get_run_row,
    save_run,
    set_state,
    tail_of,
)
from agencovery.store.postgres.effect_util import last_event, need_payload
from agencovery.store.postgres.lifecycle import finish_run, load_effects


class FlowOps(Base):
    def append_note(
        self, run_id: str, generation: int, *, tenant: str, app_kind: str, body: dict[str, Any]
    ) -> Event:
        # Sample: Append a note of 5000 bytes. Raise BODY_TOO_LARGE. Append 40 bytes. Get NOTE.
        body = _body(body, "body")
        if not _text(app_kind, "app_kind") or len(app_kind) > APP_KIND_MAX_CHARS:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "app_kind")
        if len(canonical_json(body)) > NOTE_MAX_BYTES:
            raise AgencoveryError(ErrorCode.BODY_TOO_LARGE, "note")

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            event = append_event(tx, run, EventKind.NOTE, {"app_kind": app_kind, "body": body})
            save_run(tx, run)
            return event

        return self._run(work)

    def append_engine_event(
        self, run_id: str, generation: int, *, tenant: str, kind: str, body: dict[str, Any]
    ) -> Event:
        # Sample: Append RESUMED in state RECOVERING. The state becomes RUNNING.
        body = _body(body, "body")
        if _text(kind, "kind") not in {k.value for k in ENGINE_KINDS}:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "kind")
        event_kind = EventKind(kind)
        if len(canonical_json(body)) > NOTE_MAX_BYTES:
            raise AgencoveryError(ErrorCode.BODY_TOO_LARGE, kind)

        def work(tx: Tx) -> Event:
            run = fence(tx, run_id, generation, tenant)
            event = build_event(tx, run, event_kind, body)
            if event_kind == EventKind.RESUMED:
                set_state(run, RunState.RUNNING)
            commit_event(tx, run, event)
            save_run(tx, run)
            return event

        return self._run(work)

    def checkpoint(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        state_digest: str,
        state_payload_digest: str,
        blob_digest: str | None,
        workspace_digest: str | None,
        pins_digest: str,
    ) -> CheckpointRecord:
        # Sample: Checkpoint with open intent K1. Raise OPEN_INTENT. Receipt K1. Checkpoint passes.
        for text in (state_digest, state_payload_digest, pins_digest):
            _digest(text, "digest")
        for optional in (blob_digest, workspace_digest):
            if optional is not None:
                _digest(optional, "digest")

        def work(tx: Tx) -> CheckpointRecord:
            run = fence(tx, run_id, generation, tenant)
            effects = load_effects(tx, run_id)
            if any(e.state == EffectState.INTENT for e in effects.values()):
                raise AgencoveryError(ErrorCode.OPEN_INTENT, run_id)
            need_payload(tx, tenant, state_payload_digest)
            tail = tail_of(tx, run_id)
            seq = 1 if tail is None else tail[0] + 1
            digests = tx.all(
                "SELECT digest FROM agc_events WHERE run_id = %s AND seq > %s AND seq < %s "
                "ORDER BY seq",
                (run_id, run["last_checkpoint_seq"], seq),
            )
            fields: dict[str, Any] = {
                "run_id": run_id,
                "seq": seq,
                "state_digest": state_digest,
                "state_payload_digest": state_payload_digest,
                "blob_digest": blob_digest,
                "workspace_digest": workspace_digest,
                "pins_digest": pins_digest,
                "segment_root": segment_root([d["digest"] for d in digests]),
            }
            record = CheckpointRecord(**fields, checkpoint_digest=digest_of(fields))
            event = build_event(
                tx,
                run,
                EventKind.CHECKPOINT,
                {**fields, "checkpoint_digest": record.checkpoint_digest},
                payload_digest=state_payload_digest,
            )
            commit_event(tx, run, event)
            tx.run(
                "INSERT INTO agc_checkpoints (run_id, seq, state_digest, state_payload_digest, "
                "blob_digest, workspace_digest, pins_digest, segment_root, checkpoint_digest) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                tuple(vars(record).values()),
            )
            run["last_checkpoint_seq"] = seq
            save_run(tx, run)
            return record

        return self._run(work)

    def end(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        state: RunState,
        code: ErrorCode | None,
    ) -> Event:
        # Sample: End R-TRADE-0042 as SUCCEEDED in state RUNNING. Get an ENDED event.
        # Sample: End as stale generation 1 on a NEEDS_REVIEW run. Get STALE_GENERATION.
        state = _coerce(RunState, state, "state")
        code = None if code is None else _coerce(ErrorCode, code, "code")
        _generation(generation)

        def work(tx: Tx) -> Event:
            known = get_run_row(tx, run_id, tenant)
            if state not in END_STATES:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, state.value)
            needs = state in (RunState.FAILED, RunState.LOST)
            if (code is None) == needs or (state == RunState.SUCCEEDED and code is not None):
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "code")
            if RunState(known["state"]) in END_STATES:
                # Sample: End an ended run with the same generation, state and code. Get ENDED.
                ended = last_event(tx, run_id, EventKind.ENDED)
                sent = {"state": state.value, "code": code.value if code else None}
                if ended is None or ended.generation != generation:
                    raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
                if any(ended.body.get(k) != v for k, v in sent.items()):
                    raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
                return ended
            run = fence(tx, run_id, generation, tenant)
            check_transition(RunState(run["state"]), state)
            return finish_run(tx, run, state, code)

        return self._run(work)

    def request_cancel(self, run_id: str, *, tenant: str, actor: str) -> Event:
        # Sample: Cancel a RUNNING run as U-ANA. Cancel again as U-ANA. Get the first event.
        # Sample: Cancel an ended run with no CANCEL_REQUESTED event. Raise ILLEGAL_TRANSITION.
        _name(actor, "actor")

        def work(tx: Tx) -> Event:
            run = get_run_row(tx, run_id, tenant)
            first = last_event(tx, run_id, EventKind.CANCEL_REQUESTED)
            if first is not None:
                if first.body.get("actor") != actor:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "actor")
                return first
            if RunState(run["state"]) in END_STATES:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run["state"])
            event = append_event(tx, run, EventKind.CANCEL_REQUESTED, {"actor": actor})
            run["cancel_requested"] = True
            if RunState(run["state"]) in (RunState.PENDING, RunState.NEEDS_REVIEW):
                finish_run(tx, run, RunState.CANCELLED, None)
            else:
                save_run(tx, run)
            return event

        return self._run(work)
