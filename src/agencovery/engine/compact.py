import json
from dataclasses import dataclass
from typing import Any

from agencovery.engine.lease import LeaseKeeper
from agencovery.model import (
    AgencoveryError,
    ErrorCode,
    Event,
    EventKind,
    canonical_json,
    event_digest,
    first_prev_digest,
    segment_root,
    sha256_hex,
)
from agencovery.ports import BlobStore, RunStore

CLOSED = frozenset({EventKind.EFFECT_RECEIPT.value, EventKind.EFFECT_RESOLVED.value})


@dataclass(frozen=True)
class CompactionLink:
    first_seq: int
    last_seq: int
    event_count: int
    archive_digest: str
    effect_keys: tuple[str, ...]


def event_to_plain(event: Event) -> dict[str, Any]:
    # Sample: Event 3 of R-TRADE-0042 becomes a plain map with 12 keys and the same digest.
    return {
        "v": event.v,
        "run_id": event.run_id,
        "seq": event.seq,
        "generation": event.generation,
        "kind": event.kind,
        "at": event.at,
        "effect_key": event.effect_key,
        "attempt": event.attempt,
        "body": dict(event.body),
        "payload_digest": event.payload_digest,
        "prev_digest": event.prev_digest,
        "digest": event.digest,
    }


def compacted_ranges(events: list[Event]) -> list[tuple[int, int]]:
    # Sample: One SEGMENT_COMPACTED event for seq 1 to 6. Get [(1, 6)].
    return [
        (int(e.body["first_seq"]), int(e.body["last_seq"]))
        for e in events
        if e.kind == EventKind.SEGMENT_COMPACTED.value
    ]


def open_slots(segment: list[Event], events: list[Event]) -> list[str]:
    # Sample: Intent for lot-2 in the segment has no receipt in the log. Get the key of lot-2.
    closed = {
        (e.effect_key, e.attempt) for e in events if e.kind in CLOSED and e.effect_key is not None
    }
    return sorted(
        e.effect_key
        for e in segment
        if e.kind == EventKind.EFFECT_INTENT.value
        and e.effect_key is not None
        and (e.effect_key, e.attempt) not in closed
    )


def compact_segment(
    lease: LeaseKeeper, blobs: BlobStore, *, first_seq: int, last_seq: int
) -> CompactionLink:
    # Sample: Compact events 1 to 6 that end at a CHECKPOINT. Get a link with an archive digest.
    store: RunStore = lease.store
    events = lease.call(store.read_events, lease.run_id, tenant=lease.tenant)
    segment = [e for e in events if first_seq <= e.seq <= last_seq]
    if not segment or segment[0].seq != first_seq or segment[-1].seq != last_seq:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, f"range {first_seq}-{last_seq}")
    if segment[-1].kind != EventKind.CHECKPOINT.value:
        raise AgencoveryError(ErrorCode.BAD_ARGUMENT, "segment must end at a checkpoint")
    for old_first, old_last in compacted_ranges(events):
        if first_seq <= old_last and old_first <= last_seq:
            raise AgencoveryError(ErrorCode.ALREADY_RECORDED, f"range {old_first}-{old_last}")
    if open_slots(segment, events):
        raise AgencoveryError(ErrorCode.OPEN_INTENT, ",".join(open_slots(segment, events)))
    plain = [event_to_plain(e) for e in segment]
    archive = canonical_json(
        {"run_id": lease.run_id, "first_seq": first_seq, "last_seq": last_seq, "events": plain}
    )
    archive_digest = blobs.put(archive)
    keys = tuple(sorted({e.effect_key for e in segment if e.effect_key is not None}))
    lease.call(
        store.append_engine_event,
        lease.run_id,
        lease.generation,
        tenant=lease.tenant,
        kind=EventKind.SEGMENT_COMPACTED.value,
        body={
            "first_seq": first_seq,
            "last_seq": last_seq,
            "event_count": len(segment),
            "segment_root": segment_root([e.digest for e in segment]),
            "first_prev_digest": segment[0].prev_digest,
            "last_digest": segment[-1].digest,
            "archive_digest": archive_digest,
            "effect_keys": list(keys),
        },
    )
    return CompactionLink(first_seq, last_seq, len(segment), archive_digest, keys)


def verify_archives(store: RunStore, blobs: BlobStore, run_id: str, *, tenant: str) -> int:
    # Sample: One link for events 1 to 6. The archive matches the log. Get 1. Change a byte: raise.
    events = store.read_events(run_id, tenant=tenant)
    live = {e.seq: e for e in events}
    checked = 0
    for link in [e for e in events if e.kind == EventKind.SEGMENT_COMPACTED.value]:
        body = link.body
        data = blobs.get(str(body["archive_digest"]))
        if sha256_hex(data) != body["archive_digest"]:
            raise AgencoveryError(ErrorCode.ARCHIVE_DIGEST_MISMATCH, str(body["archive_digest"]))
        _check_archive(data, run_id, body, live)
        checked += 1
    return checked


def _check_archive(data: bytes, run_id: str, body: Any, live: dict[int, Event]) -> None:
    # Sample: Archive events chain from the first prev digest to the last digest of the link.
    items = json.loads(data)["events"]
    prev = body["first_prev_digest"]
    if body["first_seq"] == 1 and prev != first_prev_digest(run_id):
        raise AgencoveryError(ErrorCode.ARCHIVE_DIGEST_MISMATCH, "first link")
    digests = []
    for item in items:
        fields = {k: v for k, v in item.items() if k != "digest"}
        if item["prev_digest"] != prev or event_digest(**fields) != item["digest"]:
            raise AgencoveryError(ErrorCode.ARCHIVE_DIGEST_MISMATCH, f"seq {item['seq']}")
        kept = live.get(item["seq"])
        if kept is not None and kept.digest != item["digest"]:
            raise AgencoveryError(ErrorCode.CHAIN_BROKEN, f"seq {item['seq']}")
        digests.append(item["digest"])
        prev = item["digest"]
    if prev != body["last_digest"] or segment_root(digests) != body["segment_root"]:
        raise AgencoveryError(ErrorCode.ARCHIVE_DIGEST_MISMATCH, "root")
