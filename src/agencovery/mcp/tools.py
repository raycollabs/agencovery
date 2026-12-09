from dataclasses import asdict, is_dataclass
from enum import Enum
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode
from agencovery.ports import Redactor, RunStore

READ_TOOL_NAMES = ("list_runs", "get_run", "read_events", "get_effects", "verify_chain")
PAGE_DEFAULT = 50
PAGE_MAX = 200


def _plain(value: Any) -> Any:
    # Sample: Turn RunState.RUNNING into "RUNNING". Turn an Event into a dict of plain values.
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return _plain(asdict(value))
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


class ReadTools:
    def __init__(self, store: RunStore, redactor: Redactor) -> None:
        # Sample: Make the tools for a SQLite store and a rule redactor. No write method exists.
        self._store = store
        self._redactor = redactor

    def _out(self, value: Any) -> dict[str, Any]:
        redacted, _ = self._redactor.redact(_plain(value))
        return dict(redacted)

    @staticmethod
    def _tenant(tenant: str) -> str:
        if not isinstance(tenant, str) or not tenant:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "tenant")
        return tenant

    def list_runs(self, *, tenant: str) -> dict[str, Any]:
        # Sample: List runs of T-ACME. Get run IDs of T-ACME only. A store with no lister raises.
        tenant = self._tenant(tenant)
        lister = getattr(self._store, "list_run_ids", None)
        if lister is None:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "store cannot list runs")
        return self._out({"runs": [run_id for owner, run_id in lister(tenant) if owner == tenant]})

    def get_run(self, *, tenant: str, run_id: str) -> dict[str, Any]:
        # Sample: Get R-TRADE-0042 of T-ACME. Get state and totals. T-BETA gets RUN_NOT_FOUND.
        run = self._store.get_run(run_id, tenant=self._tenant(tenant))
        return self._out(run)

    def read_events(
        self, *, tenant: str, run_id: str, after_seq: int = 0, limit: int = PAGE_DEFAULT
    ) -> dict[str, Any]:
        # Sample: Read 2 events after seq 0 of 5. Get seq 1 and 2 and next_after_seq 2.
        if not 1 <= limit <= PAGE_MAX or after_seq < 0:
            raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "page")
        events = self._store.read_events(run_id, tenant=self._tenant(tenant), after_seq=after_seq)
        page = events[:limit]
        more = len(events) > limit
        return self._out({"events": page, "next_after_seq": page[-1].seq if more else None})

    def get_effects(self, *, tenant: str, run_id: str) -> dict[str, Any]:
        # Sample: Get effect records of R-TRADE-0042. Lot 1 shows OK with its result digest.
        records = self._store.read_effects(run_id, tenant=self._tenant(tenant))
        return self._out({"effects": records})

    def verify_chain(self, *, tenant: str, run_id: str) -> dict[str, Any]:
        # Sample: Verify an intact run. Get ok True. A changed event raises CHAIN_BROKEN.
        self._store.verify_chain(run_id, tenant=self._tenant(tenant))
        return {"ok": True}
