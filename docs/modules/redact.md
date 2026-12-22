# Payload minimization and replay policy (R2)

`agencovery.engine.payload_policy.PayloadPolicy` enforces schema-aware minimization before persistence and separates:

- `identity_digest`: canonical business input digest (preserves differences such as `qty=1` vs `qty=2`, represents `SecretRef` by handle name only, never raw secret values).
- `redacted_body` / `display_digest`: minimized output produced by `RuleRedactor` in redact mode.
- `replay_fields`: explicit per-`operation_kind` allowlist; `check_replay_safe()` refuses any masked `[REDACTED]` sentinel so live requests are never reconstructed from placeholders.
- `minimize_result()`: covers results, probes, and manual review evidence; raises `REDACTION_FAILED` so callers preserve unresolved status if late sanitization fails.
- Unclassifiable inputs (raw objects, floats in hashed bodies, or unretainable required replay fields) fail closed with `UNSAFE_PAYLOAD` before dispatch.
