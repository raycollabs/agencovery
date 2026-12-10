# Lazy invalidation of decisions (phase 3, P3-2)

Status: phase 3 work in progress.

1. `record_decision` writes a NOTE (app kind `decision`) with the decision id, the rule id, the rule version and the effect keys the decision caused.
2. `invalidate_rule(lease, rule_id, new_version)` appends one DERIVED_INVALIDATED event for each decision that used an older version of the rule. A second call for the same version adds nothing.
3. A decision with an external effect also moves the run to NEEDS_REVIEW with the code STALE_DECISION.
4. `read_decisions(events)` marks a decision stale when a DERIVED_INVALIDATED event for a newer version exists. `require_fresh` raises STALE_DECISION for a stale decision.
5. A new decision note for the new rule version makes the decision fresh again.

Limits: the engine does not compute the new decision. The caller does this on read. PostgreSQL migration 0008 adds the event kind.
