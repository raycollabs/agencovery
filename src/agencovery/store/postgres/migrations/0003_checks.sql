-- Sample: Insert an event of kind "BOGUS". Get a check violation. A known kind passes.

ALTER TABLE agc_events
    ADD CONSTRAINT agc_events_kind_check CHECK (kind IN ('RUN_CREATED', 'CLAIMED', 'LEASE_EXPIRED', 'RESTORED', 'RESTORE_FAILED', 'EFFECT_INTENT', 'EFFECT_RECEIPT', 'EFFECT_RESOLVED', 'CHECKPOINT', 'RESUMED', 'NEEDS_REVIEW', 'REVIEW_RESOLVED', 'CANCEL_REQUESTED', 'NOTE', 'PIN_CHANGED', 'PAYLOAD_PURGED', 'ENDED')),
    ADD CONSTRAINT agc_events_generation_check CHECK (generation >= 0),
    ADD CONSTRAINT agc_events_effect_key_check CHECK (effect_key IS NULL OR effect_key ~ '^[a-f0-9]{64}$'),
    ADD CONSTRAINT agc_events_payload_digest_check
        CHECK (payload_digest IS NULL OR payload_digest ~ '^[a-f0-9]{64}$');

ALTER TABLE agc_checkpoints
    ADD CONSTRAINT agc_checkpoints_digests_check CHECK (
        state_digest ~ '^[a-f0-9]{64}$' AND state_payload_digest ~ '^[a-f0-9]{64}$' AND pins_digest ~ '^[a-f0-9]{64}$'
        AND segment_root ~ '^[a-f0-9]{64}$' AND checkpoint_digest ~ '^[a-f0-9]{64}$'
        AND (blob_digest IS NULL OR blob_digest ~ '^[a-f0-9]{64}$')
        AND (workspace_digest IS NULL OR workspace_digest ~ '^[a-f0-9]{64}$'));
