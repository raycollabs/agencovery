# Public API

Status: phase 2. This page lists the names that each package exports in `__all__`. Names that a package does not list are not public. The list is the contract for the semantic version policy in `versioning.md`.

Modules with no `__all__` list (engine, memory store, LangGraph and Deep Agents adapters) are public by their documentation page in `docs/modules/`. Their names can change before 1.0.

## `agencovery.model`

Run model, enums, digests and errors.

`ACTIVE_STATES`, `AgencoveryError`, `AnchorReceipt`, `AnchorStatus`, `CONTRACT_SCHEMA_VERSION`, `CacheEntry`, `CheckpointRecord`, `Claim`, `ClaimScope`, `Decision`, `DefiniteFailure`, `DispatchContext`, `END_STATES`, `EffectClass`, `EffectRecord`, `EffectState`, `ErrorCode`, `Event`, `EventKind`, `Outcome`, `ProbeResult`, `ProbeStatus`, `RecoveryAssessment`, `RecoveryOutcome`, `RecoveryPolicy`, `RedactMode`, `Reservation`, `RunState`, `RunView`, `SafePayload`, `SecretRef`, `TRANSITIONS`, `WAIT_STATES`, `canonical_json`, `check_transition`, `digest_of`, `effect_key_for`, `event_digest`, `first_prev_digest`, `is_digest`, `payload_address`, `require_digest`, `require_tenant`, `segment_root`, `sha256_hex`

## `agencovery.ports`

The six ports.

`BlobStore`, `Pricer`, `Reconciler`, `Redactor`, `RunStore`, `Snapshotter`

## `agencovery.export`

`send_spans`, `trajectory_spans`

## `agencovery.adapters`

Generic adapter.

`Session`, `async_effect`, `open_session`

## `agencovery.redact`

Redaction.

`RuleRedactor`, `SecretRef`

## `agencovery.snapshot`

Snapshots.

`TarSnapshotter`

## `agencovery.blob`

Blob stores.

`FilesystemBlobStore`, `S3BlobStore`

## `agencovery.store.sqlite`

SQLite store.

`DESCRIPTOR`, `SqliteStore`, `open_sqlite`

## `agencovery.store.postgres`

PostgreSQL store (extra postgres).

`DESCRIPTOR`, `PostgresStore`, `open_postgres`

## `agencovery.mcp`

MCP read tools (extra mcp).

`READ_TOOL_NAMES`, `ReadTools`
