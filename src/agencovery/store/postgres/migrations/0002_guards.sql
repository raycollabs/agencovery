-- Sample: Run UPDATE on a row of agc_events. Get SQLSTATE AGC01. The row stays unchanged.

CREATE FUNCTION agc_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'agc: % on % is refused', TG_OP, TG_TABLE_NAME USING ERRCODE = 'AGC01';
END
$$;

CREATE TRIGGER agc_events_append_only BEFORE UPDATE OR DELETE ON agc_events
    FOR EACH ROW EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_events_no_truncate BEFORE TRUNCATE ON agc_events
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_checkpoints_append_only BEFORE UPDATE OR DELETE ON agc_checkpoints
    FOR EACH ROW EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_checkpoints_no_truncate BEFORE TRUNCATE ON agc_checkpoints
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_purge_audit_append_only BEFORE UPDATE OR DELETE ON agc_purge_audit
    FOR EACH ROW EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_purge_audit_no_truncate BEFORE TRUNCATE ON agc_purge_audit
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_runs_no_delete BEFORE DELETE ON agc_runs
    FOR EACH ROW EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_runs_no_truncate BEFORE TRUNCATE ON agc_runs
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_effects_no_delete BEFORE DELETE ON agc_effects
    FOR EACH ROW EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_effects_no_truncate BEFORE TRUNCATE ON agc_effects
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_payloads_no_delete BEFORE DELETE ON agc_payloads
    FOR EACH ROW EXECUTE FUNCTION agc_refuse_change();
CREATE TRIGGER agc_payloads_no_truncate BEFORE TRUNCATE ON agc_payloads
    FOR EACH STATEMENT EXECUTE FUNCTION agc_refuse_change();

CREATE FUNCTION agc_event_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    last_row record;
BEGIN
    SELECT seq, digest INTO last_row FROM agc_events
        WHERE run_id = NEW.run_id ORDER BY seq DESC LIMIT 1;
    IF NOT FOUND THEN
        IF NEW.seq <> 1 THEN
            RAISE EXCEPTION 'agc: first event needs seq 1' USING ERRCODE = 'AGC01';
        END IF;
    ELSIF NEW.seq <> last_row.seq + 1 OR NEW.prev_digest <> last_row.digest THEN
        RAISE EXCEPTION 'agc: event does not extend the chain' USING ERRCODE = 'AGC01';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER agc_events_chain BEFORE INSERT ON agc_events
    FOR EACH ROW EXECUTE FUNCTION agc_event_insert_guard();

CREATE FUNCTION agc_transition_ok(old_state text, new_state text) RETURNS boolean
    LANGUAGE sql IMMUTABLE AS $$
    SELECT (old_state, new_state) IN (
        ('PENDING', 'RUNNING'), ('PENDING', 'RECOVERING'), ('PENDING', 'CANCELLED'),
        ('RUNNING', 'PENDING'), ('RUNNING', 'SUCCEEDED'), ('RUNNING', 'FAILED'),
        ('RUNNING', 'CANCELLED'), ('RUNNING', 'NEEDS_REVIEW'), ('RUNNING', 'RECOVERING'),
        ('RUNNING', 'LOST'),
        ('RECOVERING', 'PENDING'), ('RECOVERING', 'RUNNING'), ('RECOVERING', 'RECOVERING'),
        ('RECOVERING', 'NEEDS_REVIEW'), ('RECOVERING', 'FAILED'), ('RECOVERING', 'CANCELLED'),
        ('RECOVERING', 'LOST'),
        ('NEEDS_REVIEW', 'PENDING'), ('NEEDS_REVIEW', 'FAILED'), ('NEEDS_REVIEW', 'CANCELLED'))
$$;

CREATE FUNCTION agc_run_update_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
    IF OLD.state IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST') THEN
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

CREATE TRIGGER agc_runs_update_guard BEFORE UPDATE ON agc_runs
    FOR EACH ROW EXECUTE FUNCTION agc_run_update_guard();

CREATE FUNCTION agc_effect_update_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.run_id, NEW.effect_key, NEW.attempt, NEW.safety_class, NEW.request_digest,
        NEW.reserved_micro_usd)
       IS DISTINCT FROM
       (OLD.run_id, OLD.effect_key, OLD.attempt, OLD.safety_class, OLD.request_digest,
        OLD.reserved_micro_usd) THEN
        RAISE EXCEPTION 'agc: immutable effect column' USING ERRCODE = 'AGC01';
    END IF;
    IF OLD.state <> 'INTENT' AND NEW IS DISTINCT FROM OLD THEN
        RAISE EXCEPTION 'agc: closed effect is immutable' USING ERRCODE = 'AGC01';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER agc_effects_update_guard BEFORE UPDATE ON agc_effects
    FOR EACH ROW EXECUTE FUNCTION agc_effect_update_guard();

CREATE FUNCTION agc_payload_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.data IS NULL OR NEW.digest <> encode(sha256(NEW.data), 'hex') THEN
            RAISE EXCEPTION 'agc: payload does not match its digest' USING ERRCODE = 'AGC01';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.tenant, NEW.digest) IS DISTINCT FROM (OLD.tenant, OLD.digest) THEN
        RAISE EXCEPTION 'agc: immutable payload key' USING ERRCODE = 'AGC01';
    END IF;
    IF NEW.data IS NOT NULL AND (OLD.data IS NOT NULL
        OR NEW.digest <> encode(sha256(NEW.data), 'hex')) THEN
        RAISE EXCEPTION 'agc: payload bytes are immutable' USING ERRCODE = 'AGC01';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER agc_payloads_guard BEFORE INSERT OR UPDATE ON agc_payloads
    FOR EACH ROW EXECUTE FUNCTION agc_payload_guard();
