from dataclasses import dataclass

from agencovery.model import AgencoveryError, ErrorCode

GATE_OPENED = "GATE_OPENED"
GATE_DECIDED = "GATE_DECIDED"
TIMER_SET = "TIMER_SET"
TIMER_FIRED = "TIMER_FIRED"
GATE_KINDS = frozenset({GATE_OPENED, GATE_DECIDED, TIMER_SET, TIMER_FIRED})


@dataclass(frozen=True)
class GateView:
    gate_id: str
    proposal_digest: str
    decided: bool = False
    decision: str | None = None
    actor: str | None = None


@dataclass(frozen=True)
class TimerView:
    timer_id: str
    fire_at: str
    fired: bool = False


def check_decision(gate: GateView | None, gate_id: str, proposal_digest: str) -> None:
    # Sample: Gate G-1 holds digest D1. Decide G-1 with D2. Raise BAD_ARGUMENT. Gate stays open.
    # Sample: Gate G-1 is decided. Decide G-1 again with D1. Raise ALREADY_RECORDED.
    if gate is None:
        raise AgencoveryError(ErrorCode.NOT_FOUND, gate_id)
    if gate.proposal_digest != proposal_digest:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, f"proposal digest differs for {gate_id}")
    if gate.decided:
        raise AgencoveryError(ErrorCode.ALREADY_RECORDED, gate_id)


def apply_gate_event(
    gates: dict[str, GateView],
    timers: dict[str, TimerView],
    kind: str,
    body: dict[str, str],
) -> None:
    # Sample: Apply GATE_OPENED for G-1 with D1. Get an open gate. Fire timer T-1 twice. Fire once.
    if kind == GATE_OPENED:
        gates[body["gate_id"]] = GateView(body["gate_id"], body["proposal_digest"])
    elif kind == GATE_DECIDED and body["gate_id"] in gates:
        old = gates[body["gate_id"]]
        if not old.decided:
            gates[old.gate_id] = GateView(
                old.gate_id, old.proposal_digest, True, body["decision"], body.get("actor")
            )
    elif kind == TIMER_SET:
        timers.setdefault(body["timer_id"], TimerView(body["timer_id"], body["fire_at"]))
    elif kind == TIMER_FIRED and body["timer_id"] in timers:
        old_timer = timers[body["timer_id"]]
        timers[old_timer.timer_id] = TimerView(old_timer.timer_id, old_timer.fire_at, True)
