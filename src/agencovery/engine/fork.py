from dataclasses import dataclass

from agencovery.model import AgencoveryError, ErrorCode, Event, EventKind, RunView
from agencovery.ports import RunStore


@dataclass(frozen=True)
class Lineage:
    parent_events: list[Event]
    own_events: list[Event]

    @property
    def events(self) -> list[Event]:
        # Sample: Parent has 5 events up to the cut. Fork has 3. Get 8 events in order.
        return [*self.parent_events, *self.own_events]


def fork(
    store: RunStore,
    run_id: str,
    *,
    tenant: str,
    checkpoint_seq: int,
    request_key: str,
    max_micro_usd: int,
    actor: str,
    principal: str,
    pin_overrides: dict[str, str] | None = None,
) -> RunView:
    # Sample: Fork R-TRADE-0042 at checkpoint 5 with model scripted-2. Get a PENDING fork run.
    fork_id = store.fork_run(
        run_id,
        tenant=tenant,
        checkpoint_seq=checkpoint_seq,
        request_key=request_key,
        pin_overrides=pin_overrides,
        max_micro_usd=max_micro_usd,
        requester=actor,
        principal=principal,
    )
    return store.get_run(fork_id, tenant=tenant)


def read_lineage(store: RunStore, run_id: str, *, tenant: str) -> Lineage:
    # Sample: Read fork F1 of R-TRADE-0042 cut at 5. Get parent events 1 to 5, then F1 events.
    own = store.read_events(run_id, tenant=tenant)
    first = own[0].body if own else {}
    parent_id, cut = first.get("parent_run_id"), first.get("fork_seq")
    if parent_id is None:
        return Lineage([], own)
    if not isinstance(parent_id, str) or not isinstance(cut, int):
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "fork body")
    upper = store.read_events(parent_id, tenant=tenant)
    kept = [e for e in upper if e.seq <= cut]
    if not kept or kept[-1].kind != EventKind.CHECKPOINT.value:
        raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"cut {cut}")
    return Lineage(kept, own)
