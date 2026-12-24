# Independent audit checkpoint anchoring (R6)

`agencovery.engine.anchor` exports tenant-scoped `(tenantRef, runId, seq, chainDigest, digestFormat, checkpointAt)` checkpoints to an independently administered append-only `AnchorSink`.

- `FakeAnchorSink` enforces append-only monotonicity (`ANCHOR_ROLLBACK`), conflict refusal (`ANCHOR_MISMATCH`), versioned HMAC signing with key rotation, and offline/gap simulation.
- `AnchorCoordinator` checkpoints on cadence and terminal state without holding a DB transaction open, raising `ANCHOR_STALE` alerts when the unanchored gap exceeds `max_unanchored_interval`.
- Limitations: events appended after the last checkpoint remain exposed to privileged DB mutation until anchored; compromise of both the primary DB and the anchor trust domain defeats anchoring. Production deployments must back `AnchorSink` with an independently managed append-only store and signer.

## Configure a separate audit writer

1. Put a SQLite file on durable storage outside the run database. Give only the audit writer access.
2. Construct SqliteAnchorSink from agencovery.engine.sqlite_anchor with the path, a stable signer_id,
   a map of key versions to random keys of at least 32 bytes and the active version.
   Load keys from a separate secret manager. Retain previous verification keys during rotation.
3. Have one trusted worker call AnchorCoordinator.checkpoint_run with the store, tenant, run_id
   and a UTC time at regular intervals. Pass terminal=True on completion. The default cadence is
   40 events. Schedule this explicitly. Installation alone starts no background job.
4. Monitor coordinator alerts, storage exceptions and checkpoint age. Retry outages and verify the
   terminal receipt. Stop on a mismatch. Compare the stored prefix with an independently read
   signed receipt and verify the local event chain before using it.
5. Keep an independent copy of the latest receipt in immutable storage. File deletion or rollback
   can remove a valid suffix. The SQLite adapter verifies signatures and order on read and serializes
   appends. It cannot prevent an administrator from replacing the file. HMAC verifiers can also
   sign. Separate the writer and its keys from the primary database administrator.
