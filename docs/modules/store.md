# Module: store.memory

Status: wave 0. The PostgreSQL store is wave 1.

## Behavior

1. The store takes an optional clock function. The clock is the store clock. A worker time value never decides a lease.
2. `create_run` is idempotent for (tenant, request key). A run ID is opaque text. Do not compute it. A known key with any different argument gives ALREADY_RECORDED (see Repeat rule).
3. `create_run` checks the digest. It refuses a negative cap and a negative `max_resumes` with BAD_ARGUMENT.
4. `claim` picks PENDING runs. It also picks RUNNING or RECOVERING runs with an expired lease. The order is (created_at, run_id). The code revision must match.
5. `lease_seconds` of `claim` and `heartbeat` is an `int` (not `bool`) from 1 to 86,400 (24 hours). Else the code is BAD_ARGUMENT. The default is 30.
6. An expired claim writes LEASE_EXPIRED. A cancelled run ends as CANCELLED with no code (defect R-15). A run at the resume limit ends as FAILED with RESUME_LIMIT.
7. Each write checks the generation and the lease under one lock. A failure raises STALE_GENERATION.
8. A receipt needs an open intent. A checkpoint needs no open intent.
9. The `effect` projection changes in the same call as its event.
10. The budget check counts held reserves, HELD_UNKNOWN at the full reserve, and charges.
11. A charge above the reserve is accepted. The receipt body has `over_reserve` set to true. Later intents count the real charge.
12. Totals are lazy. A write sets `totals_dirty`. `get_run` computes the totals and clears the flag.
13. The receipt body has an optional `usage` field. It is a dict of non-negative integers.

## Effect attempts

1. One effect key gets one accepted result. An OK receipt or a HAPPENED resolution is an accepted result.
2. A new attempt after an accepted result gives ALREADY_RECORDED.
3. A new attempt while an earlier attempt is open gives OPEN_INTENT.
4. The attempt number must be the highest number plus 1. The first number is 1. Else the code is BAD_ARGUMENT.
5. A new attempt keeps the safety class of attempt 1. Else the code is BAD_ARGUMENT.
   The `write_intent` argument for the class is `safety_class`. There is no alias for the old name `kind`.
6. A new attempt is possible after an ERROR receipt. It is also possible after a CHARGED, NOT_CHARGED, NOT_HAPPENED or HELD_UNKNOWN resolution.
7. A receipt for a RESOLVED attempt gives ALREADY_RECORDED. The store appends no event. The reserve stays as the resolution set it.
8. A repeated receipt with the same outcome, error class, result digest, payload digest, charge and usage returns the stored event. `usage` None equals `{}`.
9. A different receipt for an attempt that has a receipt gives ALREADY_RECORDED (rev-003 B-02). The store appends no event.
10. `verify_chain` is the only method that raises CHAIN_BROKEN.

## Resolution

1. `resolve_review` and `write_resolved` take `result_digest` and `result_payload_digest`. Both are optional.
2. HAPPENED needs `result_digest`. Any other decision with `result_digest` gives BAD_ARGUMENT.
3. The effect record keeps `result_digest`. The engine builds its memo table from this field.
4. The event body has both fields. The event `payload_digest` is `result_payload_digest`.
5. `resolve_review` refuses an empty actor. It refuses a key that is not the key of the last NEEDS_REVIEW event.
6. `stop_state` must be FAILED or CANCELLED for every decision. Else the code is BAD_ARGUMENT (rev-004 m-44). The repeat compare uses `stop_state` only when the decision is STOP.
   `resolve_review` refuses HELD_UNKNOWN. Only the engine writes HELD_UNKNOWN through `write_resolved`.
7. `resolve_review` takes the optional keyword `review_seq` (rev-004 m-39). It is the seq of a NEEDS_REVIEW event of the key. Else the code is NOT_FOUND.
   If that review is resolved, an identical repeat returns its REVIEW_RESOLVED event. A different call gives ALREADY_RECORDED.
   If it is the open review, the call resolves it. If it is an older review that is not resolved, the code is ALREADY_RECORDED.
   With no `review_seq`, the call applies to the open review. A lost reply can then resolve a newer review. The MCP layer always sends `review_seq`.
8. CHARGED and NOT_CHARGED are valid for MODEL_CALL only. HAPPENED and NOT_HAPPENED are not valid for MODEL_CALL.
9. Agencovery cannot prove who the actor is. The adapter that calls the store must check the identity (plan 2.9 item 6).
10. `evidence_digest` has the type `str | None` in the port and in the store. The evidence is optional (plan 2.17 item 4). An operator resolution holds the digest when the operator gives one. The event body holds `null` when the operator gives none. The repeat compare treats `None` as a value.

## Cancel and end

1. `request_cancel` refuses an empty actor.
2. The identity of a cancel is (run, actor). A run has one CANCEL_REQUESTED event.
3. An identical repeat returns the first CANCEL_REQUESTED event, in each run state. The returned event never depends on a later run state.
4. A cancel by another actor gives ALREADY_RECORDED, in each run state.
5. A cancel of an ended run with no CANCEL_REQUESTED event gives ILLEGAL_TRANSITION. `resolve_review` with STOP and `stop_state` CANCELLED records the actor in its REVIEW_RESOLVED event. It writes no CANCEL_REQUESTED event. A later `request_cancel` on that run gives ILLEGAL_TRANSITION.
6. A first cancel of a PENDING or NEEDS_REVIEW run appends CANCEL_REQUESTED, then ends the run as CANCELLED with no code. The edge NEEDS_REVIEW --> CANCELLED holds for the first cancel.
7. A first cancel of a RUNNING or RECOVERING run appends CANCEL_REQUESTED and sets `cancel_requested`.
   A repeat never ends a run. A cancel that is recorded before a review does not end the run in NEEDS_REVIEW. The operator ends that run with `resolve_review` STOP and `stop_state` CANCELLED. After CONTINUE, the run is PENDING with `cancel_requested`. The next claim gives it to a worker as RECOVERING. The worker ends it as CANCELLED, or the sweep ends it after the lease.
8. `end` with a state that is not an end state gives ILLEGAL_TRANSITION. The tenant check comes first, then this check.
9. For a valid end state, the store checks the fence before the transition. A stale writer gets STALE_GENERATION.
   An ended run has no lease. `end` on an ended run gives STALE_GENERATION. One exception: the same generation, state and code as the stored ENDED event returns that event.
10. `end` as SUCCEEDED with an open intent gives OPEN_INTENT.
11. `end` as FAILED, CANCELLED or LOST sets each open reserve to HELD_UNKNOWN. The ENDED body has `open_intents`.
12. `end` takes `code: ErrorCode | None`. FAILED and LOST need a code. SUCCEEDED takes no code. CANCELLED takes no code or a code. A missing, extra or unknown code gives BAD_ARGUMENT.
13. `mark_review` takes `code: ErrorCode`. It needs an effect record for the key. No record gives NOT_FOUND. The check comes after the fence.
14. `RunView.end_code` and `RunView.wait_code` have the type `ErrorCode | None`.

## Repeat rule

1. An identical repeat of a write returns the stored event. It adds no event.
2. A repeat with one different field gives ALREADY_RECORDED. It changes nothing.
3. The store compares all fields of this table.

| Method | Identity | Compared fields |
|---|---|---|
| `create_run` | tenant, request key | spec digest, pins, code revision, max micro-USD, requester, principal, recovery policy, max resumes |
| `write_intent` | run, key, attempt | safety class, request digest, request payload digest, reserve |
| `write_receipt` | run, key, attempt | outcome, error class, result digest, result payload digest, charge, usage |
| `write_resolved` | run, key, attempt | decision, actor, evidence digest, result digest, result payload digest |
| `resolve_review` | run, key, review (the NEEDS_REVIEW event named by `review_seq`; with no `review_seq`, the open review) | the fields of `write_resolved`; `stop_state` (compared only when the decision is STOP) |
| `request_cancel` | run, actor (one CANCEL_REQUESTED event for each run) | actor |
| `end` | run | generation, state, code. Another `end` gives STALE_GENERATION. |
| `purge_payloads` | none (each call is one operator action) | none |

4. The fence check of a fenced write comes before the repeat check.

## Argument form

1. Only `run_id`, `generation` and the `digest` of `get_payload` are positional (plan 2.2, rev-003 B-04).
2. `tenant` is the first keyword-only argument. All other arguments are keyword-only, also those with a default.
3. Examples: `put_payload(*, tenant, data)`, `get_payload(digest, *, tenant)`, `heartbeat(run_id, generation, *, tenant, lease_seconds=30)`, `read_events(run_id, *, tenant, after_seq=0)`, `request_cancel(run_id, *, tenant, actor)`, `purge_payloads(run_id, *, tenant, actor, reason)`.

## Atomic refusal and enum arguments

1. Each enum argument accepts the member or its text value. The store converts it at the start. A bad value gives BAD_ARGUMENT.
2. The store builds each event body and passes it through `canonical_json` before any change.
3. A refused write leaves the run, the effects, the payloads and the events unchanged (rev-003 M-10).
   Each write builds and checks its event before it changes state.
   A body of a note or an engine event has at most 64 levels. Each method counts the levels the same way.
   The body that the caller gives is level 1. The note wrapper and the event envelope do not count.
   Level 65 gives BAD_ARGUMENT before any change. This equals plan 2.17 item 9.
   The store copies the body to a plain dict before it checks the body.
4. A float for an `int` argument gives BAD_ARGUMENT. A float inside a hashed body gives FLOAT_IN_HASHED_BODY. Another wrong type gives BAD_ARGUMENT.

## Refused calls change nothing (rev-004 M-16)

1. The store checks every argument before any change. This includes `worker`, `code_revisions` and `lease_seconds` of `claim`.
2. `claim` builds and checks the CLAIMED body before the expiry step.
3. `write_resolved` and `resolve_review` check `actor` and the event body before they change the effect row.
4. A text argument is valid UTF-8 with no lone surrogate and no U+0000. Else the code is BAD_ARGUMENT.
5. A refused call for one run never makes a later `sweep` or `claim` fail for another run or tenant.

## Type checks (rev-004 m-38)

1. Each public argument has a type check at the start of the call. A value outside the annotated type gives BAD_ARGUMENT. The store raises no raw Python error.
2. `bool` is not an `int`. An `int` is in the signed 64-bit range. A float for an `int` argument gives BAD_ARGUMENT. FLOAT_IN_HASHED_BODY comes only from a float inside a free body, such as `append_note` or `append_engine_event`.
3. `pins` is a mapping of text to text. `code_revisions` is a non-empty list or tuple of text. `usage` is a mapping or None.
4. `error_class` is text or None. `app_kind` and an engine `kind` are text. `body` of a note or engine event is a `dict`.
5. `after_seq` is an `int` from 0 up. `reason` is text. A digest argument that is not text gives BAD_ARGUMENT. One bad value has one code. The text check comes first. A digest argument with a lone surrogate or U+0000 gives BAD_ARGUMENT. Other text that is not 64 lowercase hex characters gives BAD_DIGEST.
6. Each text argument, also `tenant` of `put_payload`, is valid UTF-8 with no lone surrogate and no U+0000.
7. A BAD_ARGUMENT detail names the argument. It never holds the value. A BAD_DIGEST detail names the argument too, with no value.
   Some other codes put caller text in the detail.
   The run ID is in the detail of RUN_NOT_FOUND, STALE_GENERATION, OPEN_INTENT, BUDGET_EXCEEDED and RUN_NOT_ENDED.
   The request key is in the detail for `create_run` and ALREADY_RECORDED.
   The effect key is in the detail for `write_intent`, `write_receipt`, `write_resolved`, `mark_review` and `resolve_review`.
   The payload digest is in the detail of NOT_FOUND and PAYLOAD_PURGED. This holds for `get_payload` and each write that names a payload digest.

## Freeze scope (rev-004 m-41)

1. The kind list grows. A reader accepts an unknown kind.
2. v0.1 adds size limits for bodies and text arguments. The values are not fixed at `agc-contract-v0`.

## Tenant

1. Each method that takes `run_id` also takes the required keyword argument `tenant`.
2. The store checks the tenant first. It checks it before the fence and before the transition check of `end`.
3. A wrong tenant gives RUN_NOT_FOUND. The detail holds only the run ID. It does not say that the run exists.
4. `claim` and `sweep` take no tenant. They work on all runs.

## Log

1. The event digest covers the stored version `v`.
2. The run keeps `last_seq`. `verify_chain` compares it with the last event. A deleted last event gives CHAIN_BROKEN.
3. The store has no write method for a stored event. The tester changes events in a store subclass.

## Empty text arguments

1. An empty `tenant`, `code_revision`, `requester`, `principal` or `actor` gives BAD_ARGUMENT (rev-003 m-26).
2. `claim` refuses a text for `code_revisions` with BAD_ARGUMENT (rev-003 m-29). Pass a list.

## Copies

Each returned event is a copy. A change to it does not change the log (rev-003 m-24). `Event.body` has the type `Mapping[str, Any]`.

## Read effects

1. `read_effects(run_id, *, tenant)` returns copies of the effect rows of the run.
2. The order is effect key, then attempt.
3. A wrong tenant or an unknown run gives RUN_NOT_FOUND.

## Other methods

1. `sweep` handles each RUNNING or RECOVERING run with an expired lease. It writes one LEASE_EXPIRED event with the old generation, worker and lease end.
2. A run with a cancel request ends as CANCELLED. A run with recovery off ends as LOST with RECOVERY_OFF.
3. A run at `max_resumes` ends as FAILED with RESUME_LIMIT.
4. Any other run gets `resume_count` plus 1. It moves to PENDING with no owner and no lease. Its `wait_code` is LEASE_EXPIRED.
5. `sweep` returns the IDs of all runs that it changed. A write from the old generation gives STALE_GENERATION.
6. `mark_review` sets `wait_code` to its code. `claim` and `end` clear it. `resolve_review` clears it when it moves the run to PENDING.
7. `claim` of a swept PENDING run gives RECOVERING. It does not add 1 to `resume_count` again.
8. `append_engine_event` refuses an unknown kind with BAD_ARGUMENT. A body above 4 KiB gives BODY_TOO_LARGE.
9. `append_note` refuses an `app_kind` that is empty or longer than 64 characters.
10. `purge_payloads` needs an ended run, a non-empty actor and a non-empty `reason` (rev-004 m-43). An empty reason gives BAD_ARGUMENT.
    It has no repeat identity. Each call appends one PAYLOAD_PURGED event, also with count 0.
    It removes bytes, keeps digests and writes an audit row for each removed digest.
    A reference is the `payload_digest` of an event or a payload digest in an event body.
    The purge keeps bytes that a run of the same tenant in a non-end state refers to. A kept digest gets no audit row.
    The PAYLOAD_PURGED body is `count`, `kept_shared`, `actor` and `reason`. `kept_shared` counts the kept digests.
    A later `put_payload` of purged bytes stores the bytes again. The old audit row stays.
11. Each write that names a payload digest checks under the lock that the bytes exist for the tenant (rev-003 M-11, plan 2.11 item 6). The methods are `write_intent` (`request_payload_digest`), `write_receipt`, `write_resolved` and `resolve_review` (`result_payload_digest`), and `checkpoint` (`state_payload_digest`). A digest never put gives NOT_FOUND. A purged digest gives PAYLOAD_PURGED. An identical repeat of a stored write skips this check.
12. Each digest argument must have 64 lowercase hex characters. A trailing newline gives BAD_DIGEST.
13. Keyed payload address (plan 2.4.3 item 9, O-06). A store takes the option `payload_keys`, a map of tenant to key bytes.
    A tenant with a key gets HMAC-SHA-256 of the bytes as the address. A tenant with no key gets SHA-256 of the bytes.
    The default is no key. A payload put before a key exists keeps its plain address and stays readable.
    The same bytes for two tenants with two keys give two addresses. A keyed payload is not found by its plain digest.
    The address keeps the form of 64 lowercase hex characters. The `RunStore` signatures do not change.
    PostgreSQL stores a `keyed` flag in each payload row. The row guard checks SHA-256 only for rows with `keyed` false.
14. Payload retention. A store takes the option `payload_retention_seconds`. The default is none: payloads stay.
    A put sets the expiry to the store clock plus the retention time. A repeated put sets a new expiry.
    `sweep` purges each payload that is past its expiry. It keeps a payload that a non-end run of the same tenant refers to.
    A purge by the sweep writes one audit row with actor `sweep` and reason `retention`. It writes no run event.
    A second sweep writes no second row. A later `put_payload` of the same bytes stores them again with a new expiry.
    `sweep` returns the same list of run IDs as before.

## Event body keys

The body is inside the hash chain (rev-003 M-13, plan 2.4.2). The event row holds `effect_key` and `attempt`. The body does not repeat them.

| Kind | Body keys |
|---|---|
| RUN_CREATED | tenant, request_key, spec_digest, pins, code_revision, max_micro_usd, max_resumes, recovery_policy, requester, principal |
| CLAIMED | generation, worker, previous |
| LEASE_EXPIRED | generation, worker, lease_until |
| RESTORED, RESTORE_FAILED, RESUMED | engine body, at most 4 KiB (I2 defines the keys) |
| EFFECT_INTENT | safety_class, request_digest, request_payload_digest, reserve_micro_usd |
| EFFECT_RECEIPT | outcome, error_class, result_digest, result_payload_digest, charge_micro_usd, over_reserve, usage |
| EFFECT_RESOLVED | decision, actor, evidence_digest, result_digest, result_payload_digest |
| REVIEW_RESOLVED | decision, actor, evidence_digest, result_digest, result_payload_digest |
| CHECKPOINT | run_id, seq, state_digest, state_payload_digest, blob_digest, workspace_digest, pins_digest, segment_root, checkpoint_digest |
| NEEDS_REVIEW | code |
| CANCEL_REQUESTED | actor |
| NOTE | app_kind, body |
| PIN_CHANGED | phase 2 |
| PAYLOAD_PURGED | count, kept_shared, actor, reason |
| ENDED | state, code, open_intents |

The table has 17 kinds. RESTORED, RESTORE_FAILED and RESUMED share one row.

## Check order

A check before the tenant check reads only the call arguments. A wrong tenant on an existing run gives the same code and detail as a missing run (rev-003 ruling 2e).

## Effect key

1. The effect key is a digest of (run ID, segment start seq, step) (plan 2.4.4).
2. `write_intent`, `write_receipt`, `write_resolved`, `mark_review` and `resolve_review` check the format. A bad key gives BAD_DIGEST.
3. The store does not compute the key again. The check comes before the lock.

## Registration

The module exports `DESCRIPTOR` for the scheme `memory`. The descriptor name is `store.memory` (plan 2.17 item 11). The entry point key in `pyproject.toml` is an orch file and stays unchanged. The registry refuses a second adapter with the same name. It also refuses a second adapter for the same port and scheme.
