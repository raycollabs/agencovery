# Segment compaction (phase 3, slice A)

Status: phase 3 work in progress. This slice archives a closed segment and records a link. It does not remove event rows.

## What it does

1. `compact_segment(lease, blobs, first_seq=, last_seq=)` reads the events of the run.
2. The range must end at a CHECKPOINT. The range must not overlap an earlier compaction.
3. The range must have no intent without a receipt or a resolution.
4. The function writes the events of the range as one archive in the blob store.
5. The function appends a SEGMENT_COMPACTED event. The event holds the range, the segment root, the first previous digest, the last digest, the archive digest and the effect keys.
6. `verify_archives(store, blobs, run_id, tenant=)` reads each link. It checks the archive digest, the event digests, the chain inside the archive and the match with the live rows.

## What it does not do yet

- No event row is removed. A later slice needs a store method to move rows to the archive. That slice changes the `RunStore` port and needs the contract tag `agc-contract-v2` and a user decision.
- The kill matrix has no fault point inside compaction yet.

## Errors

- BAD_ARGUMENT: the range is empty or does not end at a CHECKPOINT.
- ALREADY_RECORDED: the range overlaps an earlier compaction.
- OPEN_INTENT: an intent in the range has no receipt.
- ARCHIVE_DIGEST_MISMATCH: the archive does not match the link.
