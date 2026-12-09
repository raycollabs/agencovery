from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agencovery.engine.gate import GateView, TimerView, apply_gate_event
from agencovery.engine.lease import LeaseKeeper
from agencovery.model import Event, digest_of
from agencovery.model.digest import rfc3339
from agencovery.ports import RunStore


@dataclass
class DueReport:
    fired: list[tuple[str, str]] = field(default_factory=list)
    expired: list[tuple[str, str]] = field(default_factory=list)


def proposal_digest_of(proposal: Any) -> str:
    # Sample: Digest {"sell": "B-77", "shares": 100}. Key order does not change the digest.
    return digest_of(proposal)


def _release(lease: LeaseKeeper) -> None:
    # Sample: Open G-1 as generation 1. The store releases the lease. The next call raises STALE.
    lease.stop()
    lease.mark_lost()


def open_gate(
    lease: LeaseKeeper, gate_id: str, proposal: Any, *, expires_at: datetime | None = None
) -> Event:
    # Sample: Open G-1 for "sell 100 shares of B-77". Run is WAITING. The lease is released.
    event = lease.call(
        lease.store.open_gate,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        gate_id=gate_id,
        proposal_digest=proposal_digest_of(proposal),
        expires_at=None if expires_at is None else rfc3339(expires_at),
    )
    _release(lease)
    return event


def decide_gate(
    store: RunStore,
    run_id: str,
    *,
    tenant: str,
    gate_id: str,
    proposal: Any,
    decision: str,
    actor: str,
) -> Event:
    # Sample: U-7 sends APPROVE for the proposal of G-1. Run is PENDING. Send again: same event.
    return store.decide_gate(
        run_id,
        tenant=tenant,
        gate_id=gate_id,
        proposal_digest=proposal_digest_of(proposal),
        decision=decision,
        actor=actor,
    )


def set_timer(lease: LeaseKeeper, timer_id: str, fire_at: datetime) -> Event:
    # Sample: Set T-1 for 09:00. The run is WAITING. The lease is released.
    event = lease.call(
        lease.store.set_timer,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        timer_id=timer_id,
        fire_at=rfc3339(fire_at),
    )
    _release(lease)
    return event


def fire_due(store: RunStore, *, now: datetime | None = None, limit: int = 100) -> DueReport:
    # Sample: T-1 is due and G-2 is past its time. Get 1 fired timer and 1 expired gate.
    return DueReport(
        fired=store.fire_due_timers(now=now, limit=limit),
        expired=store.expire_due_gates(now=now, limit=limit),
    )


def read_waits(
    store: RunStore, run_id: str, *, tenant: str
) -> tuple[dict[str, GateView], dict[str, TimerView]]:
    # Sample: Read R-TRADE-0042 from seq 0. Get G-1 decided APPROVE by U-7 and timer T-1 fired.
    gates: dict[str, GateView] = {}
    timers: dict[str, TimerView] = {}
    for event in store.read_events(run_id, tenant=tenant):
        body = {k: v for k, v in event.body.items() if isinstance(v, str)}
        apply_gate_event(gates, timers, event.kind, body)
    return gates, timers
