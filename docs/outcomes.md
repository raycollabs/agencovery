# Effect outcomes and R2/R3/R5 integration (R4)

- `EffectRunner` accepts an optional `PayloadPolicy` to minimize requests before intent storage (keeping `identity_digest` distinct from redacted display) and minimize results after target execution.
- Late redaction failure (`REDACTION_FAILED`) and result storage failure (`STORE_UNAVAILABLE`) leave the intent open for unsafe/A2A/model calls with zero raw result persistence and no blind retry.
- Uncertain receipt commits (`STORE_UNAVAILABLE` after `write_receipt`) reload authoritative receipts and reuse already-committed `OK` receipts.
- `resolve_open_intents` and `resolve_review` support `PayloadPolicy` redaction and treat non-definitive `NOT_FOUND` probes as inconclusive (`NEEDS_REVIEW`) when `require_definitive_not_found=True` or `definitive=False`.
- `outcome_view.assess_effect` projects `RecoveryAssessment` from durable records without raw requests, credentials, or stack traces.
