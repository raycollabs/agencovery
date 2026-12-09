-- Sample: Apply 0005 to a database at version 4. A run can be WAITING and a GATE_OPENED event is stored.

ALTER TABLE agc_runs DROP CONSTRAINT IF EXISTS agc_runs_state_check;
ALTER TABLE agc_runs
    ADD CONSTRAINT agc_runs_state_check CHECK (state IN (
        'PENDING', 'RUNNING', 'RECOVERING', 'NEEDS_REVIEW',
        'SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST', 'WAITING', 'SUSPENDED', 'EXPIRED'));

ALTER TABLE agc_events DROP CONSTRAINT IF EXISTS agc_events_kind_check;
ALTER TABLE agc_events
    ADD CONSTRAINT agc_events_kind_check CHECK (kind IN ('RUN_CREATED', 'CLAIMED', 'LEASE_EXPIRED', 'RESTORED', 'RESTORE_FAILED', 'EFFECT_INTENT', 'EFFECT_RECEIPT', 'EFFECT_RESOLVED', 'CHECKPOINT', 'RESUMED', 'NEEDS_REVIEW', 'REVIEW_RESOLVED', 'CANCEL_REQUESTED', 'NOTE', 'PIN_CHANGED', 'PAYLOAD_PURGED', 'ENDED', 'GATE_OPENED', 'GATE_DECIDED', 'TIMER_SET', 'TIMER_FIRED'));

CREATE OR REPLACE FUNCTION agc_transition_ok(old_state text, new_state text) RETURNS boolean
    LANGUAGE sql IMMUTABLE AS $$
    SELECT (old_state, new_state) IN (
        ('PENDING', 'RUNNING'), ('PENDING', 'RECOVERING'), ('PENDING', 'CANCELLED'),
        ('RUNNING', 'PENDING'), ('RUNNING', 'SUCCEEDED'), ('RUNNING', 'FAILED'),
        ('RUNNING', 'CANCELLED'), ('RUNNING', 'NEEDS_REVIEW'), ('RUNNING', 'RECOVERING'),
        ('RUNNING', 'LOST'),
        ('RECOVERING', 'PENDING'), ('RECOVERING', 'RUNNING'), ('RECOVERING', 'RECOVERING'),
        ('RECOVERING', 'NEEDS_REVIEW'), ('RECOVERING', 'FAILED'), ('RECOVERING', 'CANCELLED'),
        ('RECOVERING', 'LOST'),
        ('NEEDS_REVIEW', 'PENDING'), ('NEEDS_REVIEW', 'FAILED'), ('NEEDS_REVIEW', 'CANCELLED'),
        ('RUNNING', 'WAITING'), ('RUNNING', 'SUSPENDED'),
        ('WAITING', 'PENDING'), ('WAITING', 'EXPIRED'), ('WAITING', 'CANCELLED'),
        ('SUSPENDED', 'PENDING'), ('SUSPENDED', 'CANCELLED'))
$$;

CREATE OR REPLACE FUNCTION agc_run_update_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.run_id, NEW.tenant, NEW.request_key, NEW.spec_digest, NEW.code_revision, NEW.pins,
        NEW.recovery_policy, NEW.max_resumes, NEW.max_micro_usd, NEW.requester, NEW.principal,
        NEW.created_at)
       IS DISTINCT FROM
       (OLD.run_id, OLD.tenant, OLD.request_key, OLD.spec_digest, OLD.code_revision, OLD.pins,
        OLD.recovery_policy, OLD.max_resumes, OLD.max_micro_usd, OLD.requester, OLD.principal,
        OLD.created_at) THEN
        RAISE EXCEPTION 'agc: immutable run column' USING ERRCODE = 'AGC01';
    END IF;
    IF NEW.generation < OLD.generation OR NEW.resume_count < OLD.resume_count
       OR NEW.last_seq < OLD.last_seq OR NEW.last_checkpoint_seq < OLD.last_checkpoint_seq THEN
        RAISE EXCEPTION 'agc: counter moves back' USING ERRCODE = 'AGC01';
    END IF;
    IF OLD.state IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST', 'EXPIRED') THEN
        IF (NEW.state, NEW.generation, NEW.owner, NEW.lease_until, NEW.resume_count,
            NEW.cancel_requested, NEW.last_checkpoint_seq, NEW.last_seq, NEW.end_code,
            NEW.wait_code)
           IS DISTINCT FROM
           (OLD.state, OLD.generation, OLD.owner, OLD.lease_until, OLD.resume_count,
            OLD.cancel_requested, OLD.last_checkpoint_seq, OLD.last_seq, OLD.end_code,
            OLD.wait_code) THEN
            -- Sample: Payload purge adds a PAYLOAD_PURGED event. Only last_seq moves.
            IF (NEW.state, NEW.generation, NEW.owner, NEW.lease_until, NEW.resume_count,
                NEW.cancel_requested, NEW.last_checkpoint_seq, NEW.end_code, NEW.wait_code)
               IS DISTINCT FROM
               (OLD.state, OLD.generation, OLD.owner, OLD.lease_until, OLD.resume_count,
                OLD.cancel_requested, OLD.last_checkpoint_seq, OLD.end_code, OLD.wait_code) THEN
                RAISE EXCEPTION 'agc: ended run is immutable' USING ERRCODE = 'AGC01';
            END IF;
        END IF;
    ELSIF NEW.state <> OLD.state AND NOT agc_transition_ok(OLD.state, NEW.state) THEN
        RAISE EXCEPTION 'agc: transition is refused' USING ERRCODE = 'AGC01';
    END IF;
    RETURN NEW;
END
$$;
