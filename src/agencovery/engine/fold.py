from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agencovery.engine.gate import GATE_KINDS, GateView, TimerView, apply_gate_event
from agencovery.model import (
    AgencoveryError,
    CheckpointRecord,
    Decision,
    EffectClass,
    EffectState,
    ErrorCode,
    Event,
    EventKind,
    Outcome,
    Reservation,
    event_digest,
    first_prev_digest,
)

EXTERNAL_CLASSES = frozenset(
    {EffectClass.EXTERNAL_IDEMPOTENT, EffectClass.EXTERNAL_UNSAFE, EffectClass.A2A_CALL}
)
SUPERSEDED_NOTE = "engine.superseded"


@dataclass(frozen=True)
class FoldedEffect:
    key: str
    attempt: int
    safety_class: EffectClass
    request_digest: str
    request_payload_digest: str | None
    reserve_micro_usd: int
    intent_seq: int
    state: EffectState = EffectState.INTENT
    outcome: Outcome | None = None
    decision: Decision | None = None
    result_digest: str | None = None
    result_payload_digest: str | None = None
    charge_micro_usd: int = 0
    reservation: Reservation = Reservation.HELD

    @property
    def accepted(self) -> bool:
        # Sample: Receipt OK for B-77 is accepted. An ERROR receipt is not. HAPPENED is accepted.
        if self.state == EffectState.RECEIPTED:
            return self.outcome == Outcome.OK
        return self.state == EffectState.RESOLVED and self.decision == Decision.HAPPENED


@dataclass(frozen=True)
class MemoEntry:
    effect_key: str
    attempt: int
    request_digest: str
    result_digest: str | None
    result_payload_digest: str | None
    safety_class: EffectClass = EffectClass.PURE_READ


@dataclass(frozen=True)
class FoldView:
    run_id: str
    last_seq: int = 0
    last_digest: str | None = None
    checkpoint: CheckpointRecord | None = None
    segment_start_seq: int = 0
    effects: dict[tuple[str, int], FoldedEffect] = field(default_factory=dict)
    continued: frozenset[str] = frozenset()
    superseded: frozenset[str] = frozenset()
    review_key: str | None = None
    supersede_generation: dict[str, int] = field(default_factory=dict)
    continued_by: dict[str, str] = field(default_factory=dict)
    gates: dict[str, GateView] = field(default_factory=dict)
    timers: dict[str, TimerView] = field(default_factory=dict)

    @property
    def open_gates(self) -> list[GateView]:
        # Sample: Gates G-1 decided and G-2 open. Get only G-2.
        return [g for g in self.gates.values() if not g.decided]

    @property
    def pending_timers(self) -> list[TimerView]:
        # Sample: Timers T-1 fired and T-2 not fired. Get only T-2.
        return [t for t in self.timers.values() if not t.fired]

    @property
    def open_intents(self) -> list[FoldedEffect]:
        # Sample: Segment with intents of lots 1 and 2. Lot 1 has a receipt. Get only lot 2.
        found = [e for e in self.effects.values() if e.state == EffectState.INTENT]
        return sorted(found, key=lambda e: e.intent_seq)

    @property
    def memo(self) -> dict[str, MemoEntry]:
        # Sample: Booking B-77 has an OK receipt. Get one entry for its key with the result digest.
        found: dict[str, MemoEntry] = {}
        for e in sorted(self.effects.values(), key=lambda e: e.intent_seq):
            if e.accepted and e.key not in self.superseded:
                found[e.key] = MemoEntry(
                    e.key,
                    e.attempt,
                    e.request_digest,
                    e.result_digest,
                    e.result_payload_digest,
                    e.safety_class,
                )
        return found

    def later_external_write(self, effect_key: str) -> bool:
        # Sample: Key of lot 1 differs. Lot 2 booking has a receipt later. Get True.
        first = min((e.intent_seq for e in self.effects.values() if e.key == effect_key), default=0)
        return any(
            e.intent_seq > first
            and e.safety_class in EXTERNAL_CLASSES
            and e.state != EffectState.INTENT
            for e in self.effects.values()
        )


def _resolved(e: FoldedEffect, decision: Decision, body: dict[str, Any]) -> FoldedEffect:
    table = {
        Decision.CHARGED: (Reservation.COMMITTED, e.reserve_micro_usd),
        Decision.NOT_CHARGED: (Reservation.RELEASED, 0),
        Decision.HAPPENED: (Reservation.COMMITTED, 0),
        Decision.NOT_HAPPENED: (Reservation.RELEASED, 0),
        Decision.HELD_UNKNOWN: (Reservation.HELD_UNKNOWN, 0),
    }
    reservation, charge = table[decision]
    return replace(
        e,
        state=EffectState.RESOLVED,
        decision=decision,
        reservation=reservation,
        charge_micro_usd=charge,
        result_digest=body.get("result_digest"),
        result_payload_digest=body.get("result_payload_digest"),
    )


def _latest(view: dict[tuple[str, int], FoldedEffect], key: str) -> tuple[str, int] | None:
    attempts = [a for (k, a) in view if k == key]
    return (key, max(attempts)) if attempts else None


def _apply(view: FoldView, e: Event) -> FoldView:
    effects = dict(view.effects)
    continued, superseded, review = set(view.continued), set(view.superseded), view.review_key
    gens, by = dict(view.supersede_generation), dict(view.continued_by)
    checkpoint, start = view.checkpoint, view.segment_start_seq
    gates, timers = dict(view.gates), dict(view.timers)
    kind, body, key = e.kind, dict(e.body), e.effect_key
    slot = (key, e.attempt) if key is not None and e.attempt is not None else None
    if kind == EventKind.EFFECT_INTENT and slot:
        effects[slot] = FoldedEffect(
            slot[0],
            slot[1],
            EffectClass(body["safety_class"]),
            body["request_digest"],
            body["request_payload_digest"],
            body["reserve_micro_usd"],
            e.seq,
        )
    elif kind == EventKind.EFFECT_RECEIPT and slot in effects and slot:
        charge = body["charge_micro_usd"]
        released = body["outcome"] == Outcome.ERROR and charge == 0
        effects[slot] = replace(
            effects[slot],
            state=EffectState.RECEIPTED,
            outcome=Outcome(body["outcome"]),
            result_digest=body["result_digest"],
            result_payload_digest=body["result_payload_digest"],
            charge_micro_usd=charge,
            reservation=Reservation.RELEASED if released else Reservation.COMMITTED,
        )
    elif kind == EventKind.EFFECT_RESOLVED and slot in effects and slot:
        effects[slot] = _resolved(effects[slot], Decision(body["decision"]), body)
    elif kind == EventKind.NEEDS_REVIEW:
        review = key
    elif kind == EventKind.REVIEW_RESOLVED and key is not None:
        review = None
        decision = Decision(body["decision"])
        latest = _latest(effects, key)
        if decision == Decision.CONTINUE:
            continued.add(key)
            by[key] = str(body.get("actor", ""))
        elif decision != Decision.STOP and latest and effects[latest].state == EffectState.INTENT:
            effects[latest] = _resolved(effects[latest], decision, body)
    elif kind == EventKind.NOTE and body.get("app_kind") == SUPERSEDED_NOTE:
        for name in body["body"].get("keys", []):
            superseded.add(name)
            gens.setdefault(name, e.generation)
    elif kind == EventKind.CHECKPOINT:
        names = CheckpointRecord.__dataclass_fields__
        checkpoint = CheckpointRecord(**{n: body[n] for n in names})
        start = e.seq
        effects, continued, superseded, review = {}, set(), set(), None
        gens, by = {}, {}
    elif kind in GATE_KINDS:
        apply_gate_event(gates, timers, kind, body)
    elif kind == EventKind.ENDED:
        for slot_key, eff in list(effects.items()):
            if eff.state == EffectState.INTENT:
                effects[slot_key] = replace(eff, reservation=Reservation.HELD_UNKNOWN)
    return FoldView(
        view.run_id,
        e.seq,
        e.digest,
        checkpoint,
        start,
        effects,
        frozenset(continued),
        frozenset(superseded),
        review,
        gens,
        by,
        gates,
        timers,
    )


def fold(run_id: str, events: Sequence[Event], base: FoldView | None = None) -> FoldView:
    # Sample: Fold 7 events of R-TRADE-0042. Fold again. Get an equal view. The input stays as is.
    # Sample: Fold events 1 to 4, then events 5 to 7 with that base. Get the view of one fold.
    view = base or FoldView(run_id)
    for event in events:
        if event.run_id != run_id or event.seq != view.last_seq + 1:
            raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {event.seq}")
        view = _apply(view, event)
    return view


def check_chain(run_id: str, events: Sequence[Event]) -> None:
    # Sample: Check events 1 to 5 with a changed body at seq 3. Raise CHAIN_BROKEN with "seq 3".
    # Sample: Check events 41 to 50. The first event needs no earlier digest. Pass.
    prev: str | None = first_prev_digest(run_id) if events and events[0].seq == 1 else None
    for i, e in enumerate(events):
        if i and e.seq != events[i - 1].seq + 1:
            raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {e.seq}")
        if prev is not None and e.prev_digest != prev:
            raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {e.seq}")
        want = event_digest(
            run_id=e.run_id,
            seq=e.seq,
            generation=e.generation,
            kind=e.kind,
            at=e.at,
            effect_key=e.effect_key,
            attempt=e.attempt,
            body=dict(e.body),
            payload_digest=e.payload_digest,
            prev_digest=e.prev_digest,
            v=e.v,
        )
        if want != e.digest:
            raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {e.seq}")
        prev = e.digest
