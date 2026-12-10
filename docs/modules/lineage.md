# Decision lineage with two times (phase 3, P3-3)

Status: phase 3 work in progress.

Each event has a record time (`at`, set by the store). A fact note adds an event time, the time the fact is true in the real world.

1. `record_fact(lease, key, value, event_time)` writes a NOTE (app kind `fact`).
2. `known_as_of(events, key, event_time=, record_time=)` returns the fact with the latest event time that is not after the asked event time and was recorded not after the asked record time.
3. A late correction has an old event time and a new record time. A query with an early record time does not see it.
4. `decision_rule_version_at(events, decision_id, record_time)` returns the rule version that a decision note held at a record time. It raises NOT_FOUND when no note exists yet.

No new event kind or migration is needed.
