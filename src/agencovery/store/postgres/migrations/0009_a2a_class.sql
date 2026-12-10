-- Sample: Apply 0009 to a database at version 8. A2A_CALL is a valid effect safety class.

DO $$
DECLARE
    constraint_name text;
BEGIN
    SELECT conname INTO constraint_name FROM pg_constraint
    WHERE conrelid = 'agc_effects'::regclass AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%EXTERNAL_UNSAFE%';
    IF constraint_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE agc_effects DROP CONSTRAINT %I', constraint_name);
    END IF;
END $$;

ALTER TABLE agc_effects
    ADD CONSTRAINT agc_effects_safety_class_check CHECK (safety_class IN (
        'MODEL_CALL', 'PURE_READ', 'LOCAL_WRITE', 'EXTERNAL_IDEMPOTENT', 'EXTERNAL_UNSAFE', 'A2A_CALL'));
