from agencovery.model import (
    AgencoveryError,
    CheckpointRecord,
    EffectRecord,
    ErrorCode,
    Event,
    event_digest,
    first_prev_digest,
)
from agencovery.store.memory import _count
from agencovery.store.postgres.base import Base
from agencovery.store.postgres.conn import Tx
from agencovery.store.postgres.core import event_of, get_run_row
from agencovery.store.postgres.lifecycle import load_effects


class ReadOps(Base):
    def read_events(self, run_id: str, *, tenant: str, after_seq: int = 0) -> list[Event]:
        _count(after_seq, "after_seq")

        def work(tx: Tx) -> list[Event]:
            get_run_row(tx, run_id, tenant, lock=False)
            rows = tx.all(
                "SELECT * FROM agc_events WHERE run_id = %s AND seq > %s ORDER BY seq",
                (run_id, after_seq),
            )
            return [event_of(r) for r in rows]

        return self._run(work)

    def read_effects(self, run_id: str, *, tenant: str) -> list[EffectRecord]:
        # Sample: Read a run with keys B and A, attempts 2 and 1. Get A1, B1, B2 in that order.
        def work(tx: Tx) -> list[EffectRecord]:
            get_run_row(tx, run_id, tenant, lock=False)
            return list(load_effects(tx, run_id).values())

        return self._run(work)

    def latest_checkpoint(self, run_id: str, *, tenant: str) -> CheckpointRecord | None:
        def work(tx: Tx) -> CheckpointRecord | None:
            get_run_row(tx, run_id, tenant, lock=False)
            row = tx.one(
                "SELECT * FROM agc_checkpoints WHERE run_id = %s ORDER BY seq DESC LIMIT 1",
                (run_id,),
            )
            return None if row is None else CheckpointRecord(**row)

        return self._run(work)

    def verify_chain(self, run_id: str, *, tenant: str) -> None:
        # Sample: Verify a run of 5 events. Pass. Change one body. Raise CHAIN_BROKEN.
        def work(tx: Tx) -> None:
            run = get_run_row(tx, run_id, tenant, lock=False)
            rows = tx.all("SELECT * FROM agc_events WHERE run_id = %s ORDER BY seq", (run_id,))
            prev = first_prev_digest(run_id)
            for number, row in enumerate(rows, start=1):
                try:
                    e = event_of(row)
                except AgencoveryError:
                    raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {number}") from None
                try:
                    recomputed = event_digest(
                        v=e.v,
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
                    )
                except AgencoveryError:
                    recomputed = ""
                if e.seq != number or e.prev_digest != prev or recomputed != e.digest:
                    raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {number}")
                prev = e.digest
            last = rows[-1]["seq"] if rows else 0
            if last != run["last_seq"]:
                raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {run['last_seq']}")

        self._run(work)
