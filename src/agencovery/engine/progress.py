from dataclasses import dataclass

from agencovery.engine.lease import LeaseKeeper
from agencovery.model import Event, EventKind

PROGRESS_NOTE = "progress"


@dataclass(frozen=True)
class Progress:
    done: int
    total: int

    @property
    def percent(self) -> int:
        # Sample: 3 steps of 10 are done. Get 30. A total of 0 gives 0.
        return 0 if self.total <= 0 else min(100, self.done * 100 // self.total)


def record_progress(lease: LeaseKeeper, done: int, total: int) -> Event:
    # Sample: After step 3 of 10 write one progress note. The log holds done 3 and total 10.
    return lease.call(
        lease.store.append_note,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        app_kind=PROGRESS_NOTE,
        body={"done": done, "total": total},
    )


def progress_of(events: list[Event]) -> Progress | None:
    # Sample: Notes "2 of 10" then "5 of 10" give 5 of 10. No progress note gives None.
    found: Progress | None = None
    for event in events:
        if event.kind != EventKind.NOTE.value or event.body.get("app_kind") != PROGRESS_NOTE:
            continue
        body = event.body["body"]
        found = Progress(int(body["done"]), int(body["total"]))
    return found
