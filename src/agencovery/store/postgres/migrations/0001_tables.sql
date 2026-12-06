-- Sample: Apply 0001 to an empty database. Get 6 agc_ tables and the version table.

CREATE TABLE agc_runs (
    run_id text PRIMARY KEY,
    tenant text NOT NULL CHECK (tenant <> ''),
    request_key text NOT NULL CHECK (request_key <> ''),
    spec_digest text NOT NULL CHECK (spec_digest ~ '^[a-f0-9]{64}$'),
    state text NOT NULL CHECK (state IN (
        'PENDING', 'RUNNING', 'RECOVERING', 'NEEDS_REVIEW',
        'SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST')),
    code_revision text NOT NULL CHECK (code_revision <> ''),
    pins jsonb NOT NULL,
    recovery_policy text NOT NULL CHECK (recovery_policy IN ('ON', 'OFF')),
    max_resumes bigint NOT NULL CHECK (max_resumes >= 0),
    max_micro_usd bigint NOT NULL CHECK (max_micro_usd >= 0),
    requester text NOT NULL CHECK (requester <> ''),
    principal text NOT NULL CHECK (principal <> ''),
    created_at timestamptz NOT NULL,
    generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
    owner text,
    lease_until timestamptz,
    resume_count bigint NOT NULL DEFAULT 0 CHECK (resume_count >= 0),
    cancel_requested boolean NOT NULL DEFAULT false,
    last_checkpoint_seq bigint NOT NULL DEFAULT 0,
    last_seq bigint NOT NULL DEFAULT 0,
    end_code text,
    wait_code text,
    totals_dirty boolean NOT NULL DEFAULT false,
    reserved_micro_usd bigint NOT NULL DEFAULT 0 CHECK (reserved_micro_usd >= 0),
    charged_micro_usd bigint NOT NULL DEFAULT 0 CHECK (charged_micro_usd >= 0),
    UNIQUE (tenant, request_key),
    CHECK ((state IN ('RUNNING', 'RECOVERING')) = (owner IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK (owner IS NOT NULL OR lease_until IS NULL)
);

CREATE INDEX agc_runs_claim_idx ON agc_runs (state, created_at, run_id);
CREATE INDEX agc_runs_lease_idx ON agc_runs (lease_until)
    WHERE state IN ('RUNNING', 'RECOVERING');

CREATE TABLE agc_events (
    run_id text NOT NULL REFERENCES agc_runs (run_id),
    seq bigint NOT NULL CHECK (seq >= 1),
    v integer NOT NULL,
    generation bigint NOT NULL,
    kind text NOT NULL,
    at text NOT NULL,
    effect_key text,
    attempt bigint,
    body_text text NOT NULL,
    payload_digest text,
    prev_digest text NOT NULL CHECK (prev_digest ~ '^[a-f0-9]{64}$'),
    digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
    PRIMARY KEY (run_id, seq)
);

CREATE INDEX agc_events_effect_idx ON agc_events (run_id, kind, effect_key, attempt);

CREATE TABLE agc_effects (
    run_id text NOT NULL REFERENCES agc_runs (run_id),
    effect_key text NOT NULL CHECK (effect_key ~ '^[a-f0-9]{64}$'),
    attempt bigint NOT NULL CHECK (attempt >= 1),
    safety_class text NOT NULL CHECK (safety_class IN (
        'MODEL_CALL', 'PURE_READ', 'LOCAL_WRITE', 'EXTERNAL_IDEMPOTENT', 'EXTERNAL_UNSAFE')),
    request_digest text NOT NULL CHECK (request_digest ~ '^[a-f0-9]{64}$'),
    state text NOT NULL CHECK (state IN ('INTENT', 'RECEIPTED', 'RESOLVED')),
    reserved_micro_usd bigint NOT NULL CHECK (reserved_micro_usd >= 0),
    charged_micro_usd bigint NOT NULL CHECK (charged_micro_usd >= 0),
    reservation text NOT NULL CHECK (reservation IN (
        'HELD', 'HELD_UNKNOWN', 'COMMITTED', 'RELEASED')),
    outcome text CHECK (outcome IN ('OK', 'ERROR')),
    result_digest text CHECK (result_digest ~ '^[a-f0-9]{64}$'),
    decision text CHECK (decision IN (
        'CHARGED', 'NOT_CHARGED', 'HAPPENED', 'NOT_HAPPENED',
        'HELD_UNKNOWN', 'CONTINUE', 'STOP')),
    PRIMARY KEY (run_id, effect_key, attempt)
);

CREATE TABLE agc_checkpoints (
    run_id text NOT NULL REFERENCES agc_runs (run_id),
    seq bigint NOT NULL,
    state_digest text NOT NULL,
    state_payload_digest text NOT NULL,
    blob_digest text,
    workspace_digest text,
    pins_digest text NOT NULL,
    segment_root text NOT NULL,
    checkpoint_digest text NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE agc_payloads (
    tenant text NOT NULL CHECK (tenant <> ''),
    digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
    data bytea,
    purged_at timestamptz,
    PRIMARY KEY (tenant, digest),
    CHECK ((data IS NULL) = (purged_at IS NOT NULL))
);

CREATE TABLE agc_purge_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant text NOT NULL,
    run_id text NOT NULL REFERENCES agc_runs (run_id),
    digest text NOT NULL,
    actor text NOT NULL,
    reason text NOT NULL,
    at timestamptz NOT NULL
);
