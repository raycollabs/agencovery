# Payload minimization and replay policy (R2)

`agencovery.engine.payload_policy.PayloadPolicy` enforces schema-aware minimization before persistence and separates:

- `identity_digest`: canonical business input digest (preserves differences such as `qty=1` vs `qty=2`, represents `SecretRef` by handle name only, never raw secret values).
- `redacted_body` / `display_digest`: minimized output produced by `RuleRedactor` in redact mode.
- `replay_fields`: explicit per-`operation_kind` allowlist; `check_replay_safe()` refuses any masked `[REDACTED]` sentinel so live requests are never reconstructed from placeholders.
- `minimize_result()`: covers results, probes, and manual review evidence; raises `REDACTION_FAILED` so callers preserve unresolved status if late sanitization fails.
- Unclassifiable inputs (raw objects, floats in hashed bodies, or unretainable required replay fields) fail closed before dispatch. Floats retain the FLOAT_IN_HASHED_BODY error. Other invalid requests raise UNSAFE_PAYLOAD.

The runner applies the policy to direct calls, cache entries, recovered results and manual evidence.
The default rules detect known field names and patterns. Unknown text can contain private data.
Configure project-specific keys and known values before use. Use opaque handles for credentials.
Do not put private values in field names, operation identifiers, exception text or note bodies.
Do not reuse old cache namespaces until the host has inspected or purged their entries.
