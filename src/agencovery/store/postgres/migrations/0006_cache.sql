-- Sample: Apply 0006 to a database at version 5. A cache table exists and CACHE_HIT is a valid kind.

CREATE TABLE agc_cache_entries (
    tenant text NOT NULL CHECK (tenant <> ''),
    namespace text NOT NULL CHECK (namespace <> ''),
    key_digest text NOT NULL CHECK (key_digest ~ '^[a-f0-9]{64}$'),
    request bytea NOT NULL,
    response bytea NOT NULL,
    source_run_id text NOT NULL REFERENCES agc_runs (run_id),
    source_seq bigint NOT NULL CHECK (source_seq >= 0),
    entry_digest text NOT NULL CHECK (entry_digest ~ '^[a-f0-9]{64}$'),
    revoked_by text,
    revoked_reason text,
    revoked_at timestamptz,
    PRIMARY KEY (tenant, namespace, key_digest),
    CHECK ((revoked_by IS NULL) = (revoked_reason IS NULL))
);

CREATE TRIGGER agc_cache_entries_no_truncate BEFORE TRUNCATE ON agc_cache_entries
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();

ALTER TABLE agc_events DROP CONSTRAINT IF EXISTS agc_events_kind_check;
ALTER TABLE agc_events
    ADD CONSTRAINT agc_events_kind_check CHECK (kind IN ('RUN_CREATED', 'CLAIMED', 'LEASE_EXPIRED', 'RESTORED', 'RESTORE_FAILED', 'EFFECT_INTENT', 'EFFECT_RECEIPT', 'EFFECT_RESOLVED', 'CHECKPOINT', 'RESUMED', 'NEEDS_REVIEW', 'REVIEW_RESOLVED', 'CANCEL_REQUESTED', 'NOTE', 'PIN_CHANGED', 'PAYLOAD_PURGED', 'ENDED', 'GATE_OPENED', 'GATE_DECIDED', 'TIMER_SET', 'TIMER_FIRED', 'CACHE_HIT'));
