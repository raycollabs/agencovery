CREATE TRIGGER checkpoints_no_delete BEFORE DELETE ON checkpoints
BEGIN
    SELECT RAISE(ABORT, 'checkpoints are immutable');
END;

CREATE TRIGGER checkpoints_no_update BEFORE UPDATE ON checkpoints
BEGIN
    SELECT RAISE(ABORT, 'checkpoints are immutable');
END;

CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;

CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;

CREATE TABLE cache_entries (
    tenant TEXT NOT NULL CHECK (tenant <> ''),
    namespace TEXT NOT NULL CHECK (namespace <> ''),
    key_digest TEXT NOT NULL CHECK (length(key_digest) = 64),
    request BLOB NOT NULL,
    response BLOB NOT NULL,
    source_run_id TEXT NOT NULL,
    source_seq INTEGER NOT NULL CHECK (source_seq >= 0),
    entry_digest TEXT NOT NULL CHECK (length(entry_digest) = 64),
    revoked_by TEXT,
    revoked_reason TEXT,
    PRIMARY KEY (tenant, namespace, key_digest)
);

CREATE TABLE checkpoints (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    seq INTEGER NOT NULL,
    state_digest TEXT NOT NULL,
    state_payload_digest TEXT NOT NULL,
    blob_digest TEXT,
    workspace_digest TEXT,
    pins_digest TEXT NOT NULL,
    segment_root TEXT NOT NULL,
    checkpoint_digest TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE effects (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    effect_key TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    safety_class TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    reserved_micro_usd INTEGER NOT NULL,
    charged_micro_usd INTEGER NOT NULL,
    reservation TEXT NOT NULL,
    outcome TEXT,
    result_digest TEXT,
    superseded INTEGER NOT NULL,
    decision TEXT,
    PRIMARY KEY (run_id, effect_key, attempt)
);

CREATE TABLE events (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    seq INTEGER NOT NULL,
    v INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    effect_key TEXT,
    attempt INTEGER,
    body TEXT NOT NULL,
    payload_digest TEXT,
    prev_digest TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE payloads (
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    data BLOB, expires_at TEXT,
    PRIMARY KEY (tenant, digest)
);

CREATE TABLE purge_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    request_key TEXT NOT NULL,
    spec_digest TEXT NOT NULL,
    state TEXT NOT NULL,
    code_revision TEXT NOT NULL,
    pins TEXT NOT NULL,
    recovery_policy TEXT NOT NULL,
    max_resumes INTEGER NOT NULL,
    max_micro_usd INTEGER NOT NULL,
    requester TEXT NOT NULL,
    principal TEXT NOT NULL,
    created_at TEXT NOT NULL,
    generation INTEGER NOT NULL,
    owner TEXT,
    lease_until TEXT,
    resume_count INTEGER NOT NULL,
    cancel_requested INTEGER NOT NULL,
    last_checkpoint_seq INTEGER NOT NULL,
    last_seq INTEGER NOT NULL,
    end_code TEXT,
    wait_code TEXT,
    totals_dirty INTEGER NOT NULL,
    reserved_micro_usd INTEGER NOT NULL,
    charged_micro_usd INTEGER NOT NULL,
    row_version INTEGER NOT NULL,
    UNIQUE (tenant, request_key)
);

CREATE INDEX runs_open ON runs (state, code_revision, created_at, run_id);
