-- Sample: Put DR-7 for a tenant with a key. The row has keyed true and the HMAC digest.
-- Sample: Retention is 1 day. The row has expires_at one day after the put.
ALTER TABLE agc_payloads ADD COLUMN keyed boolean NOT NULL DEFAULT false;
ALTER TABLE agc_payloads ADD COLUMN expires_at timestamptz;
ALTER TABLE agc_purge_audit ALTER COLUMN run_id DROP NOT NULL;

CREATE OR REPLACE FUNCTION agc_payload_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.data IS NULL OR (NOT NEW.keyed AND NEW.digest <> encode(sha256(NEW.data), 'hex')) THEN
            RAISE EXCEPTION 'agc: payload does not match its digest' USING ERRCODE = 'AGC01';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.tenant, NEW.digest, NEW.keyed) IS DISTINCT FROM (OLD.tenant, OLD.digest, OLD.keyed) THEN
        RAISE EXCEPTION 'agc: immutable payload key' USING ERRCODE = 'AGC01';
    END IF;
    IF NEW.data IS NOT NULL AND (
        (OLD.data IS NOT NULL AND NEW.data IS DISTINCT FROM OLD.data)
        OR (NOT NEW.keyed AND NEW.digest <> encode(sha256(NEW.data), 'hex'))
    ) THEN
        RAISE EXCEPTION 'agc: payload bytes are immutable' USING ERRCODE = 'AGC01';
    END IF;
    RETURN NEW;
END
$$;
