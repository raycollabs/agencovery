# Dispatch, fencing, and cancellation (R3 / R5)

- `OperationRegistry` derives and persists a host-owned `operation_id` and stable `provider_idempotency_key` bound to `(tenant, resource, operation, input_identity_digest)`, rejecting changed inputs with `OPERATION_CONFLICT`.
- `LeaseKeeper` exposes read-only cancellation state (`cancel()`, `is_cancelled()`, `wait_cancel()`, `remaining_seconds()`, `deadline_monotonic`); `ReadOnlyCancelSignal` prevents handlers from clearing lease loss.
- `ControlledDispatcher` rechecks cancellation and ownership authority right before `gateway.send()`, and treats post-send cancellation as `DispatchOutcomeUnknown` (`EFFECT_OUTCOME_UNKNOWN`).
- `LegacyCallbackAdapter` bounds waits for non-cooperative callbacks and surfaces `DispatchOutcomeUnknown` on deadline/loss rather than claiming target cancellation.
- Note: Exactly-once remote execution is not claimed unless the target gateway enforces generation fencing (`supports_fencing=True`).
