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

CREATE TABLE payloads (
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    data BLOB,
    PRIMARY KEY (tenant, digest)
);

CREATE TABLE purge_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL
);
