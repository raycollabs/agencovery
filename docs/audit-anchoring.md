# Independent audit checkpoint anchoring (R6)

`agencovery.engine.anchor` exports tenant-scoped `(tenantRef, runId, seq, chainDigest, digestFormat, checkpointAt)` checkpoints to an independently administered append-only `AnchorSink`.

- `FakeAnchorSink` enforces append-only monotonicity (`ANCHOR_ROLLBACK`), conflict refusal (`ANCHOR_MISMATCH`), versioned HMAC signing with key rotation, and offline/gap simulation.
- `AnchorCoordinator` checkpoints on cadence and terminal state without holding a DB transaction open, raising `ANCHOR_STALE` alerts when the unanchored gap exceeds `max_unanchored_interval`.
- Limitations: events appended after the last checkpoint remain exposed to privileged DB mutation until anchored; compromise of both the primary DB and the anchor trust domain defeats anchoring. Production deployments must back `AnchorSink` with an independently managed append-only store and signer.
