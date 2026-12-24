import copy
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from agencovery import __version__
from agencovery.model import (
    ACTIVE_STATES,
    END_STATES,
    AgencoveryError,
    CheckpointRecord,
    Claim,
    Decision,
    EffectClass,
    EffectRecord,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    Outcome,
    RecoveryPolicy,
    Reservation,
    RunState,
    RunView,
    canonical_json,
    check_transition,
    digest_of,
    event_digest,
    first_prev_digest,
    payload_address,
    require_digest,
    require_tenant,
    segment_root,
)
from agencovery.model.digest import (
    EVENT_EXTRA_LEVELS,
    EVENT_VERSION,
    INT_MAX,
    INT_MIN,
    MAX_DEPTH,
    _canonical_json_levels,
    parse_rfc3339,
    rfc3339,
)
from agencovery.model.events import APP_KIND_MAX_CHARS, ENGINE_KINDS, NOTE_MAX_BYTES
from agencovery.ports import RunStore
from agencovery.registry import AdapterDescriptor
from agencovery.store.memory_cache import CacheKey, CacheMixin, CacheRow

_E = TypeVar("_E")
LEASE_MAX_SECONDS = 86400


def _coerce(kind: type[_E], value: object, name: str) -> _E:
    # Sample: Coerce "FAILED" to RunState. Get RunState.FAILED. Coerce "NOPE". Raise BAD_ARGUMENT.
    try:
        return kind(value)  # type: ignore[call-arg]
    except (ValueError, TypeError):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name) from None


def _count(value: object, name: str, minimum: int = 0) -> int:
    # Sample: Check reserve 1.5. Raise BAD_ARGUMENT. Check 40000. Return 40000.
    if type(value) is not int or not minimum <= value <= INT_MAX:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    return value


def _lease(value: object) -> int:
    # Sample: Check lease 0 or 86401. Raise BAD_ARGUMENT. Check 30. Return 30.
    seconds = _count(value, "lease_seconds", 1)
    if seconds > LEASE_MAX_SECONDS:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "lease_seconds")
    return seconds


def _text(value: object, name: str) -> str:
    # Sample: Check "W" plus U+0000, or a lone surrogate. Raise BAD_ARGUMENT. Check "W1". Return it.
    if not isinstance(value, str) or "\x00" in value:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name) from None
    return value


def _digest(value: object, name: str) -> str:
    # Sample: Check "abc" for "effect_key". Raise BAD_DIGEST with detail "effect_key". No value.
    _text(value, name)
    try:
        return require_digest(value)
    except AgencoveryError:
        raise AgencoveryError(ErrorCode.BAD_DIGEST, name) from None


def _time(value: object, name: str) -> str:
    # Sample: Check "tomorrow". Raise BAD_ARGUMENT. Check "2026-12-07T09:00:00.000000Z". Return it.
    text = _text(value, name)
    try:
        parse_rfc3339(text)
    except ValueError:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name) from None
    return text


def _generation(value: object) -> int:
    # Sample: Check generation True. Raise BAD_ARGUMENT. Check 1. Return 1.
    if type(value) is not int or not INT_MIN <= value <= INT_MAX:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "generation")
    return value


def _text_map(value: object, name: str) -> dict[str, str]:
    # Sample: Check pins {"model": 7}. Raise BAD_ARGUMENT. Check {"model": "m-1"}. Return a copy.
    if not isinstance(value, Mapping):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    for key, item in value.items():
        _text(key, name)
        _text(item, name)
    return dict(value)


def _plain(value: Any, depth: int = 0) -> Any:
    # Sample: Copy a dict subclass with 65 levels. Raise BAD_ARGUMENT. Copy 64 levels. Get dicts.
    if isinstance(value, dict | list | tuple):
        if depth >= MAX_DEPTH:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "nesting is too deep")
        if isinstance(value, dict):
            return {key: _plain(item, depth + 1) for key, item in list(value.items())}
        return [_plain(item, depth + 1) for item in list(value)]
    return value


def _body(value: object, name: str) -> dict[str, Any]:
    # Sample: Check a note body [1]. Raise BAD_ARGUMENT. Check {"lot": "lot-1"}. Return a copy.
    if not isinstance(value, dict):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    copied: dict[str, Any] = _plain(value)
    return copied


def _name(value: object, name: str) -> str:
    # Sample: Check actor "". Raise BAD_ARGUMENT. Check actor "O-7". Return "O-7".
    if not _text(value, name):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, name)
    return str(value)


def _stored(body: dict[str, Any]) -> dict[str, Any]:
    # Sample: Check a body with charge 1.5. Raise FLOAT_IN_HASHED_BODY. State stays unchanged.
    result: dict[str, Any] = json.loads(_canonical_json_levels(body, EVENT_EXTRA_LEVELS - 1))
    return result


@dataclass
class _Run:
    run_id: str
    tenant: str
    request_key: str
    spec_digest: str
    state: RunState
    code_revision: str
    pins: dict[str, str]
    recovery_policy: RecoveryPolicy
    max_resumes: int
    max_micro_usd: int
    requester: str
    principal: str
    created_at: str
    generation: int = 0
    owner: str | None = None
    lease_until: str | None = None
    resume_count: int = 0
    cancel_requested: bool = False
    last_checkpoint_seq: int = 0
    last_seq: int = 0
    end_code: ErrorCode | None = None
    wait_code: ErrorCode | None = None
    totals_dirty: bool = False
    reserved_micro_usd: int = 0
    charged_micro_usd: int = 0
    events: list[Event] = field(default_factory=list)
    effects: dict[tuple[str, int], EffectRecord] = field(default_factory=dict)
    checkpoints: list[CheckpointRecord] = field(default_factory=list)


class MemoryStore(CacheMixin):
    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
        *,
        payload_keys: Mapping[str, bytes] | None = None,
        payload_retention_seconds: int | None = None,
    ) -> None:
        # Sample: Make a store with a fake clock at 10:00:00. Claim for 30 s. Lease ends 10:00:30.
        # Sample: Key T-ACME. Keep payloads 86400 s. A put for T-ACME gives an HMAC digest.
        self._payload_keys: dict[str, bytes] = dict(payload_keys or {})
        self._payload_retention = payload_retention_seconds
        self._payload_expiry: dict[tuple[str, str], str] = {}
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._runs: dict[str, _Run] = {}
        self._requests: dict[tuple[str, str], str] = {}
        self._payloads: dict[tuple[str, str], bytes | None] = {}
        self._purge_audit: list[dict[str, Any]] = []
        self._cache: dict[CacheKey, CacheRow] = {}

    def health(self) -> None:
        return None

    def _now(self) -> datetime:
        return self._clock().astimezone(UTC)

    def _get(self, run_id: str, tenant: str) -> _Run:
        # Sample: Get R-TRADE-0042 of T-ACME as T-OTHER. Raise RUN_NOT_FOUND with the ID only.
        _text(run_id, "run_id")
        _name(tenant, "tenant")
        run = self._runs.get(run_id)
        if run is None or run.tenant != tenant:
            raise AgencoveryError(ErrorCode.RUN_NOT_FOUND, run_id)
        return run

    def _lease_text(self, seconds: int) -> str:
        return rfc3339(self._now() + timedelta(seconds=seconds))

    def _fence(self, run_id: str, generation: int, tenant: str) -> _Run:
        # Sample: Write as generation 1 after the run moved to generation 2. Raise STALE_GENERATION.
        _generation(generation)
        run = self._get(run_id, tenant)
        live = run.state in ACTIVE_STATES and run.lease_until is not None
        if not live or generation != run.generation:
            raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
        if parse_rfc3339(run.lease_until or "") <= self._now():
            raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
        return run

    def _build(
        self,
        run: _Run,
        kind: EventKind,
        body: dict[str, Any],
        *,
        effect_key: str | None = None,
        attempt: int | None = None,
        payload_digest: str | None = None,
        generation: int | None = None,
    ) -> Event:
        # Sample: Build a note of 64 levels before any state change. A body of 65 levels raises.
        stored = _stored(body)
        generation = run.generation if generation is None else generation
        seq = len(run.events) + 1
        prev = run.events[-1].digest if run.events else first_prev_digest(run.run_id)
        at = rfc3339(self._now())
        digest = event_digest(
            run_id=run.run_id,
            seq=seq,
            generation=generation,
            kind=kind.value,
            at=at,
            effect_key=effect_key,
            attempt=attempt,
            body=stored,
            payload_digest=payload_digest,
            prev_digest=prev,
        )
        return Event(
            EVENT_VERSION,
            run.run_id,
            seq,
            generation,
            kind.value,
            at,
            effect_key,
            attempt,
            stored,
            payload_digest,
            prev,
            digest,
        )

    def _commit(self, run: _Run, event: Event) -> Event:
        run.events.append(event)
        run.last_seq = event.seq
        return copy.deepcopy(event)

    def _append(self, run: _Run, kind: EventKind, body: dict[str, Any], **extra: Any) -> Event:
        return self._commit(run, self._build(run, kind, body, **extra))

    def _set_state(self, run: _Run, new: RunState) -> None:
        check_transition(run.state, new)
        run.state = new
        if new not in ACTIVE_STATES:
            run.owner = None
            run.lease_until = None

    def _finish(self, run: _Run, state: RunState, code: ErrorCode | None) -> Event:
        # Sample: End a FAILED run with 1 open intent. The reserve is HELD_UNKNOWN. Body: 1.
        check_transition(run.state, state)
        open_keys = [k for k, e in run.effects.items() if e.state == EffectState.INTENT]
        if open_keys and state == RunState.SUCCEEDED:
            raise AgencoveryError(ErrorCode.OPEN_INTENT, run.run_id)
        body = {
            "state": state.value,
            "code": code.value if code else None,
            "open_intents": len(open_keys),
        }
        event = self._build(run, EventKind.ENDED, body)
        for key in open_keys:
            run.effects[key] = replace(run.effects[key], reservation=Reservation.HELD_UNKNOWN)
        run.totals_dirty = run.totals_dirty or bool(open_keys)
        self._set_state(run, state)
        run.end_code = code
        run.wait_code = None
        return self._commit(run, event)

    def _view(self, run: _Run) -> RunView:
        if run.totals_dirty:
            held = {"HELD", "HELD_UNKNOWN"}
            run.reserved_micro_usd = sum(
                e.reserved_micro_usd for e in run.effects.values() if e.reservation.value in held
            )
            run.charged_micro_usd = sum(e.charged_micro_usd for e in run.effects.values())
            run.totals_dirty = False
        return RunView(
            run_id=run.run_id,
            tenant=run.tenant,
            request_key=run.request_key,
            spec_digest=run.spec_digest,
            state=run.state,
            generation=run.generation,
            owner=run.owner,
            lease_until=run.lease_until,
            resume_count=run.resume_count,
            max_resumes=run.max_resumes,
            code_revision=run.code_revision,
            pins=dict(run.pins),
            recovery_policy=run.recovery_policy,
            cancel_requested=run.cancel_requested,
            last_seq=len(run.events),
            last_checkpoint_seq=run.last_checkpoint_seq,
            max_micro_usd=run.max_micro_usd,
            reserved_micro_usd=run.reserved_micro_usd,
            charged_micro_usd=run.charged_micro_usd,
            totals_dirty=False,
            end_code=run.end_code,
            requester=run.requester,
            principal=run.principal,
            created_at=run.created_at,
            wait_code=run.wait_code,
        )

    def create_run(
        self,
        *,
        tenant: str,
        request_key: str,
        spec_digest: str,
        pins: dict[str, str],
        code_revision: str,
        max_micro_usd: int,
        requester: str,
        principal: str,
        recovery_policy: RecoveryPolicy = RecoveryPolicy.ON,
        max_resumes: int = 3,
    ) -> str:
        # Sample: Create run for T-ACME and "trade-0042" twice. Get the same run ID both times.
        _digest(spec_digest, "spec_digest")
        policy = _coerce(RecoveryPolicy, recovery_policy, "recovery_policy")
        _count(max_micro_usd, "max_micro_usd")
        _count(max_resumes, "max_resumes")
        pins = _text_map(pins, "pins")
        for text, name in (
            (tenant, "tenant"),
            (request_key, "request_key"),
            (code_revision, "code_revision"),
            (requester, "requester"),
            (principal, "principal"),
        ):
            _name(text, name)
        body = _stored(
            {
                "tenant": tenant,
                "request_key": request_key,
                "spec_digest": spec_digest,
                "pins": pins,
                "code_revision": code_revision,
                "max_micro_usd": max_micro_usd,
                "max_resumes": max_resumes,
                "recovery_policy": policy.value,
                "requester": requester,
                "principal": principal,
            }
        )
        with self._lock:
            known = self._requests.get((tenant, request_key))
            if known is not None:
                old = self._runs[known]
                same = (
                    old.spec_digest == spec_digest
                    and old.pins == pins
                    and old.code_revision == code_revision
                    and old.max_micro_usd == max_micro_usd
                    and old.requester == requester
                    and old.principal == principal
                    and old.recovery_policy == policy
                    and old.max_resumes == max_resumes
                )
                if not same:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, request_key)
                return known
            run_id = "R-" + digest_of([tenant, request_key])[:16]
            if run_id in self._runs:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "run ID in use")
            run = _Run(
                run_id=run_id,
                tenant=tenant,
                request_key=request_key,
                spec_digest=spec_digest,
                state=RunState.PENDING,
                code_revision=code_revision,
                pins=dict(pins),
                recovery_policy=policy,
                max_resumes=max_resumes,
                max_micro_usd=max_micro_usd,
                requester=requester,
                principal=principal,
                created_at=rfc3339(self._now()),
            )
            event = self._build(run, EventKind.RUN_CREATED, body)
            self._runs[run_id] = run
            self._requests[(tenant, request_key)] = run_id
            self._commit(run, event)
            return run_id

    def fork_run(
        self,
        parent_run_id: str,
        *,
        tenant: str,
        checkpoint_seq: int,
        request_key: str,
        pin_overrides: dict[str, str] | None = None,
        max_micro_usd: int,
        requester: str,
        principal: str,
        recovery_policy: RecoveryPolicy = RecoveryPolicy.ON,
        max_resumes: int = 3,
    ) -> str:
        # Sample: Fork R-TRADE-0042 at checkpoint 3. Get a new PENDING run with events 1 and 2.
        # Sample: Fork with model scripted-2. Get a PIN_CHANGED event 3 with old and new pins.
        # Sample: Fork twice with the same request key. Get the same run ID. No new events.
        policy = _coerce(RecoveryPolicy, recovery_policy, "recovery_policy")
        _count(checkpoint_seq, "checkpoint_seq", 1)
        _count(max_micro_usd, "max_micro_usd")
        _count(max_resumes, "max_resumes")
        overrides = _text_map({} if pin_overrides is None else pin_overrides, "pin_overrides")
        for text, name in (
            (parent_run_id, "parent_run_id"),
            (tenant, "tenant"),
            (request_key, "request_key"),
            (requester, "requester"),
            (principal, "principal"),
        ):
            _name(text, name)
        with self._lock:
            parent = self._get(parent_run_id, tenant)
            cut = next((c for c in parent.checkpoints if c.seq == checkpoint_seq), None)
            if cut is None:
                raise AgencoveryError(ErrorCode.NOT_FOUND, f"checkpoint {checkpoint_seq}")
            pins = {**parent.pins, **overrides}
            changed = {k: v for k, v in pins.items() if parent.pins.get(k) != v}
            change = _stored({"old": {k: parent.pins.get(k) for k in changed}, "new": changed})
            lineage = {"parent_run_id": parent.run_id, "fork_seq": cut.seq}
            known = self._requests.get((tenant, request_key))
            if known is not None:
                old = self._runs[known]
                same = (
                    old.events[0].body.get("parent_run_id") == parent.run_id
                    and old.events[0].body.get("fork_seq") == cut.seq
                    and old.pins == pins
                    and old.max_micro_usd == max_micro_usd
                    and old.requester == requester
                    and old.principal == principal
                    and old.recovery_policy == policy
                    and old.max_resumes == max_resumes
                )
                if not same:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, request_key)
                return known
            run_id = "R-" + digest_of([tenant, request_key])[:16]
            if run_id in self._runs:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "run ID in use")
            self._need_payload(tenant, cut.state_payload_digest)
            body = _stored(
                {
                    "tenant": tenant,
                    "request_key": request_key,
                    "spec_digest": parent.spec_digest,
                    "pins": parent.pins,
                    "code_revision": parent.code_revision,
                    "max_micro_usd": max_micro_usd,
                    "max_resumes": max_resumes,
                    "recovery_policy": policy.value,
                    "requester": requester,
                    "principal": principal,
                    **lineage,
                }
            )
            run = _Run(
                run_id=run_id,
                tenant=tenant,
                request_key=request_key,
                spec_digest=parent.spec_digest,
                state=RunState.PENDING,
                code_revision=parent.code_revision,
                pins=dict(parent.pins),
                recovery_policy=policy,
                max_resumes=max_resumes,
                max_micro_usd=max_micro_usd,
                requester=requester,
                principal=principal,
                created_at=rfc3339(self._now()),
            )
            event = self._build(run, EventKind.RUN_CREATED, body)
            self._runs[run_id] = run
            self._requests[(tenant, request_key)] = run_id
            self._commit(run, event)
            self._write_checkpoint(
                run,
                tenant,
                state_digest=cut.state_digest,
                state_payload_digest=cut.state_payload_digest,
                blob_digest=cut.blob_digest,
                workspace_digest=cut.workspace_digest,
                pins_digest=cut.pins_digest,
            )
            if changed:
                self._append(run, EventKind.PIN_CHANGED, change)
                run.pins = pins
            return run_id

    def get_run(self, run_id: str, *, tenant: str) -> RunView:
        with self._lock:
            return self._view(self._get(run_id, tenant))

    def claim(
        self, *, tenant: str, worker: str, code_revisions: list[str], lease_seconds: int = 30
    ) -> Claim | None:
        # Sample: Claim R-TRADE-0042 for T-ACME as W1. Never return or mutate a T-BETA run.
        scoped_tenant = require_tenant(tenant)
        _name(scoped_tenant, "tenant")
        _lease(lease_seconds)
        _name(worker, "worker")
        if not isinstance(code_revisions, list | tuple) or not code_revisions:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "code_revisions")
        for revision in code_revisions:
            _name(revision, "code_revisions")
        _stored({"generation": 1, "worker": worker, "previous": RunState.PENDING.value})
        with self._lock:
            now = self._now()
            for run in sorted(self._runs.values(), key=lambda r: (r.created_at, r.run_id)):
                if run.tenant != scoped_tenant:
                    continue
                if run.code_revision not in code_revisions:
                    continue
                expired = run.state in ACTIVE_STATES and parse_rfc3339(run.lease_until or "") < now
                if run.state != RunState.PENDING and not (
                    expired and run.recovery_policy == RecoveryPolicy.ON
                ):
                    continue
                previous = run.owner
                if expired and not self._expire(run):
                    continue
                had_claim = run.last_checkpoint_seq > 0 or any(
                    e.kind == EventKind.CLAIMED.value for e in run.events
                )
                old_state = run.state
                new_state = RunState.RECOVERING if expired or had_claim else RunState.RUNNING
                check_transition(old_state, new_state)
                body = {"generation": run.generation + 1, "worker": worker}
                body["previous"] = old_state.value
                event = self._build(run, EventKind.CLAIMED, body, generation=run.generation + 1)
                run.generation += 1
                run.owner = worker
                run.wait_code = None
                run.lease_until = self._lease_text(lease_seconds)
                run.state = new_state
                self._commit(run, event)
                return Claim(self._view(run), expired, previous)
            return None

    def _end_expired(self, run: _Run) -> bool:
        # Sample: Expire R-TRADE-0042 at resume limit 0. It ends FAILED with RESUME_LIMIT. Get True.
        old = {"generation": run.generation, "worker": run.owner, "lease_until": run.lease_until}
        self._append(run, EventKind.LEASE_EXPIRED, old)
        if run.cancel_requested:
            self._finish(run, RunState.CANCELLED, None)
        elif run.recovery_policy == RecoveryPolicy.OFF:
            self._finish(run, RunState.LOST, ErrorCode.RECOVERY_OFF)
        elif run.resume_count >= run.max_resumes:
            self._finish(run, RunState.FAILED, ErrorCode.RESUME_LIMIT)
        else:
            return False
        return True

    def _expire(self, run: _Run) -> bool:
        if self._end_expired(run):
            return False
        run.resume_count += 1
        return True

    def check_dispatch(self, run_id: str, generation: int, *, tenant: str) -> None:
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            if run.cancel_requested:
                raise AgencoveryError(ErrorCode.DISPATCH_CANCELLED, run_id)

    def heartbeat(
        self, run_id: str, generation: int, *, tenant: str, lease_seconds: int = 30
    ) -> str:
        # Sample: Heartbeat as generation 1 at 10:00:10 with 30 s. Get lease end 10:00:40.
        _lease(lease_seconds)
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            run.lease_until = self._lease_text(lease_seconds)
            return run.lease_until

    def read_events(self, run_id: str, *, tenant: str, after_seq: int = 0) -> list[Event]:
        _count(after_seq, "after_seq")
        with self._lock:
            found = self._get(run_id, tenant).events
            return [copy.deepcopy(e) for e in found if e.seq > after_seq]

    def read_effects(self, run_id: str, *, tenant: str) -> list[EffectRecord]:
        # Sample: Read a run with keys B and A, attempts 2 and 1. Get A1, B1, B2 in that order.
        with self._lock:
            found = self._get(run_id, tenant).effects
            return [replace(found[key]) for key in sorted(found)]

    def verify_chain(self, run_id: str, *, tenant: str) -> None:
        # Sample: Verify a run of 5 events. Pass. Change one body. Raise CHAIN_BROKEN.
        with self._lock:
            run = self._get(run_id, tenant)
            prev = first_prev_digest(run_id)
            for number, e in enumerate(run.events, start=1):
                recomputed = event_digest(
                    v=e.v,
                    run_id=e.run_id,
                    seq=e.seq,
                    generation=e.generation,
                    kind=e.kind,
                    at=e.at,
                    effect_key=e.effect_key,
                    attempt=e.attempt,
                    body=e.body,
                    payload_digest=e.payload_digest,
                    prev_digest=e.prev_digest,
                )
                if e.seq != number or e.prev_digest != prev or recomputed != e.digest:
                    raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {number}")
                prev = e.digest
            if (run.events[-1].seq if run.events else 0) != run.last_seq:
                raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {run.last_seq}")

    def _last_event(self, run: _Run, kind: EventKind) -> Event | None:
        # Sample: Ask for the last NEEDS_REVIEW event of a run with none. Get None.
        for event in reversed(run.events):
            if event.kind == kind.value:
                return event
        return None

    def _find_event(self, run: _Run, kind: EventKind, key: str, attempt: int) -> Event:
        for event in run.events:
            if event.kind == kind.value and event.effect_key == key and event.attempt == attempt:
                return event
        raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "event missing")

    def _repeat(self, stored: Event, sent: dict[str, Any]) -> Event:
        # Sample: Repeat a receipt with charge 90 instead of 100. Get ALREADY_RECORDED. No event.
        for name, value in sent.items():
            if name == "usage":
                same = (stored.body.get(name) or {}) == (value or {})
            else:
                same = stored.body.get(name) == value
            if not same:
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, name)
        return copy.deepcopy(stored)

    def _need_payload(self, tenant: str, digest: str | None) -> None:
        # Sample: Name a digest never put. Raise NOT_FOUND. Name a purged one. Raise PAYLOAD_PURGED.
        if digest is None:
            return
        if (tenant, digest) not in self._payloads:
            raise AgencoveryError(ErrorCode.NOT_FOUND, digest)
        if self._payloads[(tenant, digest)] is None:
            raise AgencoveryError(ErrorCode.PAYLOAD_PURGED, digest)

    def _committed_total(self, run: _Run) -> int:
        held = (Reservation.HELD, Reservation.HELD_UNKNOWN)
        return sum(
            e.reserved_micro_usd if e.reservation in held else e.charged_micro_usd
            for e in run.effects.values()
        )

    def _accepted(self, effect: EffectRecord) -> bool:
        ok = effect.state == EffectState.RECEIPTED and effect.outcome == Outcome.OK
        happened = effect.state == EffectState.RESOLVED and effect.decision == Decision.HAPPENED
        return ok or happened

    def _check_new_attempt(
        self, run: _Run, key: str, attempt: int, safety_class: EffectClass
    ) -> None:
        # Sample: Attempt 1 of lot-1 has an OK receipt. Write attempt 2. Get ALREADY_RECORDED.
        earlier = {a: e for (k, a), e in run.effects.items() if k == key}
        if any(self._accepted(e) for e in earlier.values()):
            raise AgencoveryError(ErrorCode.ALREADY_RECORDED, key)
        if any(e.state == EffectState.INTENT for e in earlier.values()):
            raise AgencoveryError(ErrorCode.OPEN_INTENT, key)
        if attempt != max(earlier, default=0) + 1:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "attempt number")
        if earlier and earlier[1].safety_class != safety_class:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "safety class")

    def write_intent(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        effect_key: str,
        attempt: int,
        safety_class: EffectClass,
        request_digest: str,
        request_payload_digest: str | None,
        reserve_micro_usd: int,
    ) -> Event:
        # Sample: Write intent with key "lot-1". Get BAD_DIGEST. Use the digest of the key. Pass.
        _digest(effect_key, "effect_key")
        _digest(request_digest, "request_digest")
        if request_payload_digest is not None:
            _digest(request_payload_digest, "request_payload_digest")
        safety_class = _coerce(EffectClass, safety_class, "safety_class")
        _count(reserve_micro_usd, "reserve_micro_usd")
        _count(attempt, "attempt", 1)
        sent = _stored(
            {
                "safety_class": safety_class.value,
                "request_digest": request_digest,
                "request_payload_digest": request_payload_digest,
                "reserve_micro_usd": reserve_micro_usd,
            }
        )
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            known = run.effects.get((effect_key, attempt))
            if known is not None:
                stored = self._find_event(run, EventKind.EFFECT_INTENT, effect_key, attempt)
                return self._repeat(stored, sent)
            self._need_payload(tenant, request_payload_digest)
            self._check_new_attempt(run, effect_key, attempt, safety_class)
            if self._committed_total(run) + reserve_micro_usd > run.max_micro_usd:
                raise AgencoveryError(ErrorCode.BUDGET_EXCEEDED, run_id)
            event = self._build(
                run,
                EventKind.EFFECT_INTENT,
                sent,
                effect_key=effect_key,
                attempt=attempt,
                payload_digest=request_payload_digest,
            )
            run.effects[(effect_key, attempt)] = EffectRecord(
                run_id,
                effect_key,
                attempt,
                safety_class,
                request_digest,
                EffectState.INTENT,
                reserve_micro_usd,
                0,
                Reservation.HELD,
            )
            run.totals_dirty = True
            return self._commit(run, event)

    def write_receipt(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        effect_key: str,
        attempt: int,
        outcome: Outcome,
        error_class: str | None,
        result_digest: str | None,
        result_payload_digest: str | None,
        charge_micro_usd: int,
        usage: dict[str, int] | None = None,
    ) -> Event:
        # Sample: Write receipt for a valid key with no intent. Raise RECEIPT_WITHOUT_INTENT.
        _digest(effect_key, "effect_key")
        for text in (result_digest, result_payload_digest):
            if text is not None:
                _digest(text, "digest")
        outcome = _coerce(Outcome, outcome, "outcome")
        _count(charge_micro_usd, "charge_micro_usd")
        _count(attempt, "attempt", 1)
        if error_class is not None:
            _text(error_class, "error_class")
        if usage is not None and not isinstance(usage, Mapping):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "usage")
        usage = None if usage is None else dict(usage)
        if any(type(v) is not int or v < 0 for v in (usage or {}).values()):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "usage")
        _stored({"error_class": error_class, "usage": usage})
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            effect = run.effects.get((effect_key, attempt))
            if effect is None:
                raise AgencoveryError(ErrorCode.RECEIPT_WITHOUT_INTENT, effect_key)
            if effect.state != EffectState.INTENT:
                if effect.state == EffectState.RECEIPTED:
                    # Sample: OK receipt for B-77 attempt 1. Send ERROR. Get ALREADY_RECORDED.
                    stored = self._find_event(run, EventKind.EFFECT_RECEIPT, effect_key, attempt)
                    sent = {
                        "outcome": outcome.value,
                        "error_class": error_class,
                        "result_digest": result_digest,
                        "result_payload_digest": result_payload_digest,
                        "charge_micro_usd": charge_micro_usd,
                        "usage": usage,
                    }
                    return self._repeat(stored, sent)
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, effect_key)
            self._need_payload(tenant, result_payload_digest)
            others = (e for (k, a), e in run.effects.items() if k == effect_key and a != attempt)
            if any(self._accepted(e) for e in others):
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, effect_key)
            released = outcome == Outcome.ERROR and charge_micro_usd == 0
            body = _stored(
                {
                    "outcome": outcome.value,
                    "error_class": error_class,
                    "result_digest": result_digest,
                    "result_payload_digest": result_payload_digest,
                    "charge_micro_usd": charge_micro_usd,
                    "over_reserve": charge_micro_usd > effect.reserved_micro_usd,
                    "usage": usage,
                }
            )
            event = self._build(
                run,
                EventKind.EFFECT_RECEIPT,
                body,
                effect_key=effect_key,
                attempt=attempt,
                payload_digest=result_payload_digest,
            )
            run.effects[(effect_key, attempt)] = replace(
                effect,
                state=EffectState.RECEIPTED,
                charged_micro_usd=charge_micro_usd,
                reservation=Reservation.RELEASED if released else Reservation.COMMITTED,
                outcome=outcome,
                result_digest=result_digest,
            )
            run.totals_dirty = True
            return self._commit(run, event)

    def _check_decision_input(
        self,
        decision: Decision,
        actor: str,
        digests: tuple[str | None, ...],
        result_digest: str | None,
    ) -> None:
        # Sample: Resolve HAPPENED with no result digest. Get BAD_ARGUMENT. Add it. Pass.
        _name(actor, "actor")
        for text in digests:
            if text is not None:
                _digest(text, "digest")
        if (decision == Decision.HAPPENED) != (result_digest is not None):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "result digest")

    def _apply_decision(
        self, run: _Run, key: str, attempt: int, decision: Decision, result_digest: str | None
    ) -> None:
        effect = run.effects.get((key, attempt))
        if effect is None or effect.state != EffectState.INTENT:
            raise AgencoveryError(ErrorCode.RECEIPT_WITHOUT_INTENT, key)
        model_call = effect.safety_class == EffectClass.MODEL_CALL
        if decision in (Decision.CHARGED, Decision.NOT_CHARGED) and not model_call:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
        if decision in (Decision.HAPPENED, Decision.NOT_HAPPENED) and model_call:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
        table = {
            Decision.CHARGED: (Reservation.COMMITTED, effect.reserved_micro_usd),
            Decision.NOT_CHARGED: (Reservation.RELEASED, 0),
            Decision.HAPPENED: (Reservation.COMMITTED, 0),
            Decision.NOT_HAPPENED: (Reservation.RELEASED, 0),
            Decision.HELD_UNKNOWN: (Reservation.HELD_UNKNOWN, 0),
        }
        if decision not in table:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
        reservation, charged = table[decision]
        run.effects[(key, attempt)] = replace(
            effect,
            state=EffectState.RESOLVED,
            reservation=reservation,
            charged_micro_usd=charged,
            result_digest=result_digest,
            decision=decision,
        )
        run.totals_dirty = True

    def write_resolved(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        effect_key: str,
        attempt: int,
        decision: Decision,
        actor: str,
        evidence_digest: str | None,
        result_digest: str | None = None,
        result_payload_digest: str | None = None,
    ) -> Event:
        # Sample: Resolve open model call as HELD_UNKNOWN. Reserve 40000 stays held in full.
        _digest(effect_key, "effect_key")
        decision = _coerce(Decision, decision, "decision")
        _count(attempt, "attempt", 1)
        self._check_decision_input(
            decision, actor, (evidence_digest, result_digest, result_payload_digest), result_digest
        )
        body = {
            "decision": decision.value,
            "actor": actor,
            "evidence_digest": evidence_digest,
            "result_digest": result_digest,
            "result_payload_digest": result_payload_digest,
        }
        _stored(body)
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            known = run.effects.get((effect_key, attempt))
            if known is not None and known.state == EffectState.RESOLVED:
                stored = self._find_event(run, EventKind.EFFECT_RESOLVED, effect_key, attempt)
                return self._repeat(stored, body)
            self._need_payload(tenant, result_payload_digest)
            event = self._build(
                run,
                EventKind.EFFECT_RESOLVED,
                body,
                effect_key=effect_key,
                attempt=attempt,
                payload_digest=result_payload_digest,
            )
            self._apply_decision(run, effect_key, attempt, decision, result_digest)
            return self._commit(run, event)

    def append_note(
        self, run_id: str, generation: int, *, tenant: str, app_kind: str, body: dict[str, Any]
    ) -> Event:
        # Sample: Append a note of 5000 bytes. Raise BODY_TOO_LARGE. Append 40 bytes. Get NOTE.
        body = _body(body, "body")
        if not _text(app_kind, "app_kind") or len(app_kind) > APP_KIND_MAX_CHARS:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "app_kind")
        if len(canonical_json(body)) > NOTE_MAX_BYTES:
            raise AgencoveryError(ErrorCode.BODY_TOO_LARGE, "note")
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            return self._append(run, EventKind.NOTE, {"app_kind": app_kind, "body": body})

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
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            event = self._build(run, event_kind, body)
            if event_kind == EventKind.RESUMED:
                self._set_state(run, RunState.RUNNING)
            return self._commit(run, event)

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
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            if any(e.state == EffectState.INTENT for e in run.effects.values()):
                raise AgencoveryError(ErrorCode.OPEN_INTENT, run_id)
            return self._write_checkpoint(
                run,
                tenant,
                state_digest=state_digest,
                state_payload_digest=state_payload_digest,
                blob_digest=blob_digest,
                workspace_digest=workspace_digest,
                pins_digest=pins_digest,
            )

    def _write_checkpoint(
        self,
        run: _Run,
        tenant: str,
        *,
        state_digest: str,
        state_payload_digest: str,
        blob_digest: str | None,
        workspace_digest: str | None,
        pins_digest: str,
    ) -> CheckpointRecord:
        # Sample: Write a checkpoint after event 5. The record has seq 6 and a segment root.
        self._need_payload(tenant, state_payload_digest)
        seq = len(run.events) + 1
        root = segment_root([e.digest for e in run.events if run.last_checkpoint_seq < e.seq < seq])
        fields: dict[str, Any] = {
            "run_id": run.run_id,
            "seq": seq,
            "state_digest": state_digest,
            "state_payload_digest": state_payload_digest,
            "blob_digest": blob_digest,
            "workspace_digest": workspace_digest,
            "pins_digest": pins_digest,
            "segment_root": root,
        }
        record = CheckpointRecord(**fields, checkpoint_digest=digest_of(fields))
        self._append(
            run,
            EventKind.CHECKPOINT,
            {**fields, "checkpoint_digest": record.checkpoint_digest},
            payload_digest=state_payload_digest,
        )
        run.checkpoints.append(record)
        run.last_checkpoint_seq = seq
        return record

    def latest_checkpoint(self, run_id: str, *, tenant: str) -> CheckpointRecord | None:
        with self._lock:
            found = self._get(run_id, tenant).checkpoints
            return found[-1] if found else None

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
        with self._lock:
            known = self._get(run_id, tenant)
            if state not in END_STATES:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, state.value)
            needs = state in (RunState.FAILED, RunState.LOST)
            if (code is None) == needs or (state == RunState.SUCCEEDED and code is not None):
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "code")
            if known.state in END_STATES:
                # Sample: End an ended run with the same generation, state and code. Get ENDED.
                ended = self._last_event(known, EventKind.ENDED)
                sent = {"state": state.value, "code": code.value if code else None}
                if ended is None or ended.generation != generation:
                    raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
                if any(ended.body.get(k) != v for k, v in sent.items()):
                    raise AgencoveryError(ErrorCode.STALE_GENERATION, run_id)
                return copy.deepcopy(ended)
            run = self._fence(run_id, generation, tenant)
            check_transition(run.state, state)
            return self._finish(run, state, code)

    def request_cancel(self, run_id: str, *, tenant: str, actor: str) -> Event:
        # Sample: Cancel a RUNNING run as U-ANA. Cancel again as U-ANA. Get the first event.
        # Sample: Cancel an ended run with no CANCEL_REQUESTED event. Raise ILLEGAL_TRANSITION.
        _name(actor, "actor")
        with self._lock:
            run = self._get(run_id, tenant)
            first = self._last_event(run, EventKind.CANCEL_REQUESTED)
            if first is not None:
                if first.body.get("actor") != actor:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "actor")
                return copy.deepcopy(first)
            if run.state in END_STATES:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run.state.value)
            event = self._append(run, EventKind.CANCEL_REQUESTED, {"actor": actor})
            run.cancel_requested = True
            if run.state in (
                RunState.PENDING,
                RunState.NEEDS_REVIEW,
                RunState.WAITING,
                RunState.SUSPENDED,
            ):
                self._finish(run, RunState.CANCELLED, None)
            return event

    def mark_review(
        self, run_id: str, generation: int, *, tenant: str, effect_key: str, code: ErrorCode
    ) -> Event:
        # Sample: Mark review with MODEL_CALL_UNKNOWN. The state becomes NEEDS_REVIEW.
        _digest(effect_key, "effect_key")
        code = _coerce(ErrorCode, code, "code")
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            if not any(k == effect_key for (k, _) in run.effects):
                raise AgencoveryError(ErrorCode.NOT_FOUND, effect_key)
            body = {"code": code.value}
            event = self._build(run, EventKind.NEEDS_REVIEW, body, effect_key=effect_key)
            self._set_state(run, RunState.NEEDS_REVIEW)
            run.wait_code = code
            return self._commit(run, event)

    def _review_repeat(
        self,
        run: _Run,
        key: str,
        sent: dict[str, Any],
        stop_state: RunState,
        review_seq: int | None,
    ) -> Event | None:
        # Sample: Resolve a closed review again as STOP with FAILED. Same input returns the event.
        # Sample: Resolve review_seq 9 that no NEEDS_REVIEW event has. Raise NOT_FOUND.
        events = run.events
        marks = [i for i, e in enumerate(events) if e.kind == EventKind.NEEDS_REVIEW.value]
        if review_seq is None:
            if run.state == RunState.NEEDS_REVIEW or not marks:
                return None
            start = marks[-1]
            if events[start].effect_key != key:
                return None
        else:
            start = review_seq - 1
            if start not in marks or events[start].effect_key != key:
                raise AgencoveryError(ErrorCode.NOT_FOUND, "review_seq")
        later = [m for m in marks if m > start]
        stop = later[0] if later else len(events)
        for i in range(start + 1, stop):
            if events[i].kind != EventKind.REVIEW_RESOLVED.value:
                continue
            stored = self._repeat(events[i], sent)
            if sent["decision"] == Decision.STOP.value:
                nxt = events[i + 1] if i + 1 < len(events) else None
                if nxt is None or nxt.body.get("state") != stop_state.value:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "stop_state")
            return stored
        if review_seq is not None and start != marks[-1]:
            raise AgencoveryError(ErrorCode.ALREADY_RECORDED, "review_seq")
        return None

    def resolve_review(
        self,
        run_id: str,
        *,
        tenant: str,
        effect_key: str,
        decision: Decision,
        actor: str,
        evidence_digest: str | None,
        result_digest: str | None = None,
        result_payload_digest: str | None = None,
        stop_state: RunState = RunState.FAILED,
        review_seq: int | None = None,
    ) -> Event:
        # Sample: Resolve as the requester U-ANA. Get PERMISSION_DENIED. Resolve as O-7. Pass.
        if review_seq is not None:
            _count(review_seq, "review_seq", 1)
        _digest(effect_key, "effect_key")
        decision = _coerce(Decision, decision, "decision")
        stop_state = _coerce(RunState, stop_state, "stop_state")
        if stop_state not in (RunState.FAILED, RunState.CANCELLED):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "stop_state")
        self._check_decision_input(
            decision, actor, (evidence_digest, result_digest, result_payload_digest), result_digest
        )
        if decision == Decision.HELD_UNKNOWN:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, decision.value)
        sent = {
            "decision": decision.value,
            "actor": actor,
            "evidence_digest": evidence_digest,
            "result_digest": result_digest,
            "result_payload_digest": result_payload_digest,
        }
        _stored(sent)
        with self._lock:
            run = self._get(run_id, tenant)
            again = self._review_repeat(run, effect_key, sent, stop_state, review_seq)
            if again is not None:
                return again
            if run.state != RunState.NEEDS_REVIEW:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run.state.value)
            marked = self._last_event(run, EventKind.NEEDS_REVIEW)
            if marked is None or marked.effect_key != effect_key:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "key not under review")
            if actor in (run.requester, run.principal):
                raise AgencoveryError(ErrorCode.PERMISSION_DENIED, "actor")
            self._need_payload(tenant, result_payload_digest)
            event = self._build(
                run,
                EventKind.REVIEW_RESOLVED,
                sent,
                effect_key=effect_key,
                payload_digest=result_payload_digest,
            )
            if decision not in (Decision.STOP, Decision.CONTINUE):
                attempts = [a for (k, a) in run.effects if k == effect_key]
                latest = max(attempts, default=0)
                self._apply_decision(run, effect_key, latest, decision, result_digest)
            self._commit(run, event)
            if decision == Decision.STOP:
                self._finish(run, stop_state, ErrorCode.OPERATOR_STOP)
            else:
                self._set_state(run, RunState.PENDING)
                run.wait_code = None
            return event

    def put_payload(self, *, tenant: str, data: bytes) -> str:
        # Sample: Put b"order 100 shares" for T-ACME twice. Get the same digest both times.
        _name(tenant, "tenant")
        if not isinstance(data, bytes):
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "data")
        with self._lock:
            digest = payload_address(data, self._payload_keys.get(tenant))
            self._payloads[(tenant, digest)] = data
            if self._payload_retention is None:
                self._payload_expiry.pop((tenant, digest), None)
            else:
                self._payload_expiry[(tenant, digest)] = self._lease_text(self._payload_retention)
        return digest

    def get_payload(self, digest: str, *, tenant: str) -> bytes:
        # Sample: Get "abc". Raise BAD_DIGEST with detail "digest". The value is not in the detail.
        _digest(digest, "digest")
        _name(tenant, "tenant")
        with self._lock:
            if (tenant, digest) not in self._payloads:
                raise AgencoveryError(ErrorCode.NOT_FOUND, digest)
            data = self._payloads[(tenant, digest)]
        if data is None:
            raise AgencoveryError(ErrorCode.PAYLOAD_PURGED, digest)
        return data

    def _payload_refs(self, run: _Run) -> set[str]:
        # Sample: Run A has result_payload_digest D1 in a body and payload_digest D2. Get {D1, D2}.
        found: set[str] = set()
        for event in run.events:
            if event.payload_digest:
                found.add(event.payload_digest)
            for key, value in event.body.items():
                if key.endswith("payload_digest") and isinstance(value, str):
                    found.add(value)
        return found

    def purge_payloads(self, run_id: str, *, tenant: str, actor: str, reason: str) -> int:
        # Sample: Purge an ended run with 3 payloads. Get 3. Read one. Raise PAYLOAD_PURGED.
        # Sample: Purge the same run again with reason "". Raise BAD_ARGUMENT. With a reason, get 0.
        _name(actor, "actor")
        _name(reason, "reason")
        with self._lock:
            run = self._get(run_id, tenant)
            if run.state not in END_STATES:
                raise AgencoveryError(ErrorCode.RUN_NOT_ENDED, run_id)
            wanted = self._payload_refs(run)
            live: set[str] = set()
            for other in self._runs.values():
                if other.tenant == run.tenant and other.state not in END_STATES:
                    live |= self._payload_refs(other)
            purged: list[str] = []
            kept = 0
            for digest in sorted(wanted):
                if self._payloads.get((run.tenant, digest)) is None:
                    continue
                if digest in live:
                    kept += 1
                    continue
                purged.append(digest)
            count = len(purged)
            body = {"count": count, "kept_shared": kept, "actor": actor, "reason": reason}
            event = self._build(run, EventKind.PAYLOAD_PURGED, body)
            for digest in purged:
                self._payloads[(run.tenant, digest)] = None
                self._purge_audit.append(
                    {"tenant": run.tenant, "digest": digest, "actor": actor, "reason": reason}
                )
            self._commit(run, event)
            return count

    def _expire_payloads(self, now: datetime, *, tenant: str | None = None) -> None:
        # Sample: DR-7 expired 1 h ago and no live run names it. Purge it. Write 1 audit row.
        # Sample: DR-8 expired but a RUNNING run names it. Keep it. Write no audit row.
        live: dict[str, set[str]] = {}
        for run in self._runs.values():
            if tenant is not None and run.tenant != tenant:
                continue
            if run.state not in END_STATES:
                live.setdefault(run.tenant, set()).update(self._payload_refs(run))
        for (row_tenant, digest), expiry in sorted(self._payload_expiry.items()):
            if tenant is not None and row_tenant != tenant:
                continue
            if parse_rfc3339(expiry) > now or digest in live.get(row_tenant, set()):
                continue
            del self._payload_expiry[(row_tenant, digest)]
            if self._payloads.get((row_tenant, digest)) is None:
                continue
            self._payloads[(row_tenant, digest)] = None
            self._purge_audit.append(
                {"tenant": row_tenant, "digest": digest, "actor": "sweep", "reason": "retention"}
            )

    def sweep(self, *, tenant: str | None = None, global_maintenance: bool = False) -> list[str]:
        # Sample: Sweep a RUNNING run with expired lease, recovery on. Get its ID. State PENDING.
        # Sample: Sweep with tenant="T-ACME". Never touch T-BETA runs or payloads.
        if tenant is None and not global_maintenance:
            raise AgencoveryError(
                ErrorCode.TENANT_SCOPE_REQUIRED,
                "sweep requires tenant or explicit global_maintenance=True",
            )
        scoped_tenant = require_tenant(tenant) if tenant is not None else None
        ended: list[str] = []
        with self._lock:
            now = self._now()
            self._expire_payloads(now, tenant=scoped_tenant)
            for run in sorted(self._runs.values(), key=lambda r: (r.created_at, r.run_id)):
                if scoped_tenant is not None and run.tenant != scoped_tenant:
                    continue
                if run.state not in ACTIVE_STATES or parse_rfc3339(run.lease_until or "") >= now:
                    continue
                if not self._end_expired(run):
                    run.resume_count += 1
                    self._set_state(run, RunState.PENDING)
                    run.wait_code = ErrorCode.LEASE_EXPIRED
                ended.append(run.run_id)
        return ended

    def _gate_events(self, run: _Run, gate_id: str) -> tuple[Event | None, Event | None]:
        # Sample: Read gate G-1 of R-TRADE-0042. Get its GATE_OPENED event and its decision or None.
        opened = decided = None
        for e in run.events:
            if e.body.get("gate_id") != gate_id:
                continue
            if e.kind == EventKind.GATE_OPENED.value:
                opened = e
            elif e.kind == EventKind.GATE_DECIDED.value and decided is None:
                decided = e
        return opened, decided

    def _wait(self, run: _Run, kind: EventKind, body: dict[str, Any]) -> Event:
        # Sample: Open gate G-1 with 1 open intent. Raise OPEN_INTENT. The state stays RUNNING.
        if any(e.state == EffectState.INTENT for e in run.effects.values()):
            raise AgencoveryError(ErrorCode.OPEN_INTENT, run.run_id)
        if run.state != RunState.RUNNING:
            raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run.state.value)
        event = self._build(run, kind, body)
        self._set_state(run, RunState.WAITING)
        return self._commit(run, event)

    def open_gate(
        self,
        run_id: str,
        generation: int,
        *,
        tenant: str,
        gate_id: str,
        proposal_digest: str,
        expires_at: str | None = None,
    ) -> Event:
        # Sample: Open G-1 for digest D1 of "sell 100 shares of B-77". The state becomes WAITING.
        _name(gate_id, "gate_id")
        _digest(proposal_digest, "proposal_digest")
        if expires_at is not None:
            _time(expires_at, "expires_at")
        body = {"gate_id": gate_id, "proposal_digest": proposal_digest, "expires_at": expires_at}
        _stored(body)
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            if self._gate_events(run, gate_id)[0] is not None:
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, gate_id)
            return self._wait(run, EventKind.GATE_OPENED, body)

    def decide_gate(
        self,
        run_id: str,
        *,
        tenant: str,
        gate_id: str,
        proposal_digest: str,
        decision: str,
        actor: str,
    ) -> Event:
        # Sample: Send APPROVE for D2 to a gate with D1. Raise BAD_ARGUMENT. The run stays WAITING.
        # Sample: Send APPROVE for D1 two times. The second call returns the first event.
        _name(gate_id, "gate_id")
        _digest(proposal_digest, "proposal_digest")
        _name(decision, "decision")
        _name(actor, "actor")
        body = {
            "gate_id": gate_id,
            "proposal_digest": proposal_digest,
            "decision": decision,
            "actor": actor,
        }
        _stored(body)
        with self._lock:
            run = self._get(run_id, tenant)
            opened, decided = self._gate_events(run, gate_id)
            if opened is None:
                raise AgencoveryError(ErrorCode.NOT_FOUND, gate_id)
            if opened.body["proposal_digest"] != proposal_digest:
                raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "proposal_digest")
            if decided is not None:
                if decided.body["decision"] != decision:
                    raise AgencoveryError(ErrorCode.ALREADY_RECORDED, gate_id)
                return copy.deepcopy(decided)
            if run.state != RunState.WAITING:
                raise AgencoveryError(ErrorCode.ILLEGAL_TRANSITION, run.state.value)
            event = self._build(run, EventKind.GATE_DECIDED, body)
            self._set_state(run, RunState.PENDING)
            return self._commit(run, event)

    def set_timer(
        self, run_id: str, generation: int, *, tenant: str, timer_id: str, fire_at: str
    ) -> Event:
        # Sample: Set T-1 for 09:00 in RUNNING. The state becomes WAITING. Set T-1 again: refused.
        _name(timer_id, "timer_id")
        _time(fire_at, "fire_at")
        body = {"timer_id": timer_id, "fire_at": fire_at}
        with self._lock:
            run = self._fence(run_id, generation, tenant)
            if any(e.body.get("timer_id") == timer_id for e in run.events):
                raise AgencoveryError(ErrorCode.ALREADY_RECORDED, timer_id)
            return self._wait(run, EventKind.TIMER_SET, body)

    def _last_wait(self, run: _Run) -> Event | None:
        # Sample: Timer T-1 fired. Gate G-1 opened later. The last wait event is GATE_OPENED.
        kinds = (EventKind.GATE_OPENED.value, EventKind.TIMER_SET.value)
        return next((e for e in reversed(run.events) if e.kind in kinds), None)

    def _waiting(self, now: datetime | None) -> tuple[datetime, list[_Run]]:
        stamp = self._now() if now is None else now.astimezone(UTC)
        found = [r for r in self._runs.values() if r.state == RunState.WAITING]
        return stamp, sorted(found, key=lambda r: (r.created_at, r.run_id))

    def fire_due_timers(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[tuple[str, str]]:
        # Sample: T-1 is due at 09:00. Call at 09:01. Get (R-1, T-1). Call again: none.
        _count(limit, "limit", 1)
        fired: list[tuple[str, str]] = []
        with self._lock:
            stamp, runs = self._waiting(now)
            for run in runs:
                last = self._last_wait(run)
                if last is None or last.kind != EventKind.TIMER_SET.value or len(fired) >= limit:
                    continue
                if parse_rfc3339(last.body["fire_at"]) > stamp:
                    continue
                timer_id = str(last.body["timer_id"])
                self._append(run, EventKind.TIMER_FIRED, {"timer_id": timer_id})
                self._set_state(run, RunState.PENDING)
                fired.append((run.run_id, timer_id))
        return fired

    def expire_due_gates(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> list[tuple[str, str]]:
        # Sample: Gate G-1 expires at 09:00. Call at 09:01 with no decision. The run is EXPIRED.
        _count(limit, "limit", 1)
        expired: list[tuple[str, str]] = []
        with self._lock:
            stamp, runs = self._waiting(now)
            for run in runs:
                last = self._last_wait(run)
                if last is None or last.kind != EventKind.GATE_OPENED.value:
                    continue
                if last.body.get("expires_at") is None or len(expired) >= limit:
                    continue
                if parse_rfc3339(last.body["expires_at"]) > stamp:
                    continue
                self._finish(run, RunState.EXPIRED, None)
                expired.append((run.run_id, str(last.body["gate_id"])))
        return expired


def open_memory(url: str) -> RunStore:
    # Sample: Open "memory://". Get an empty store. Open it again. Get a new empty store.
    return MemoryStore()


DESCRIPTOR = AdapterDescriptor(
    name="store.memory",
    port="RunStore",
    version=__version__,
    capabilities=frozenset({"volatile"}),
    schemes=("memory",),
    factory=open_memory,
)
