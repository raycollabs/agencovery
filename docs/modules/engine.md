# Module: engine

Status: phase 1. The engine talks to the store only through the `RunStore` port.
Each call uses keyword-only arguments, the generation fence and the store clock.
The engine uses the ports `Snapshotter` and `BlobStore`. Other lanes build them.

## engine.fold

1. `fold(run_id, events, base=None)` is a pure function. It reads only events.
2. A fold of events 1 to 5 and then 6 to 9 with that base equals one fold of events 1 to 9.
3. A CHECKPOINT event starts a new segment. The view then holds only the effects after the checkpoint.
4. `segment_start_seq` is the seq of the last CHECKPOINT event. It is 0 before the first one.
5. The view has the open intents, the memo table, the continued keys and the superseded keys.
6. The memo table maps an effect key to the accepted result. An OK receipt or a HAPPENED resolution is accepted.
7. A NOTE with `app_kind` `engine.superseded` marks the keys in its body as superseded.
   The store has no method to flag a receipt. Thus the engine records the flag as a note.
   The fold also keeps the generation of each such NOTE for each key (`supersede_generation`).
   Known gap (ENG-2): the store keeps no actor on a NOTE. An application NOTE with `app_kind` `engine.superseded`
   changes the memo in the same way. A replay of that key then gives ALREADY_RECORDED. Contract v1 item: a store flag or a reserved `engine.` prefix for `append_note`.
   The threat model lists this gap.
8. A gap or a wrong run in the sequence gives CHAIN_BROKEN.
9. `check_chain` recomputes each event digest and each link. It accepts a list that starts after seq 1.
   The first event of such a list has no earlier digest to compare.
10. Run totals come from `get_run`. The fold covers one segment only.

## Tests

| Class | Function | Goal |
|---|---|---|
| TestFold | `test_fold_is_pure_and_repeatable` | Give the same view for the same events. |
| TestFold | `test_incremental_fold_equals_full_fold` | Prove that a fold in two parts equals one fold. |
| TestFold | `test_fold_reports_open_intent_and_memo` | Show the open intent of lot 2 and the memo of lot 1. |
| TestFold | `test_fold_from_checkpoint_equals_full_fold` | Start a segment at a CHECKPOINT event. |
| TestFold | `test_fold_refuses_gap_in_sequence` | Refuse a missing event. |
| TestChain | `test_chain_check_detects_changed_event` | Detect a changed byte in one event. |
| TestChain | `test_chain_check_accepts_a_segment_with_no_first_event` | Accept a list that starts after seq 1. |
| TestChain | `test_chain_check_detects_wrong_link` | Detect a wrong `prev_digest`. |

Sample walkthroughs.

1. `test_fold_is_pure_and_repeatable`. Run B-77 of T-ACME books lot 1 and opens lot 2. Fold the 5 events two times. The two views are equal. The event list is unchanged.
2. `test_incremental_fold_equals_full_fold`. Fold events 1 to 3. Fold events 4 and 5 with that base. The result equals the fold of events 1 to 5.
3. `test_fold_reports_open_intent_and_memo`. Lot 1 has a receipt of 100 shares. Lot 2 has no receipt. The view has one open intent and one memo entry.
4. `test_fold_from_checkpoint_equals_full_fold`. Checkpoint after lot 1. The fold holds the new record and the one intent after it.
5. `test_fold_refuses_gap_in_sequence`. Fold events 1, 2 and 4. The fold raises CHAIN_BROKEN.
6. `test_chain_check_detects_changed_event`. Change the reserve of lot 2 from 0 to 5. The check raises CHAIN_BROKEN at that seq.
7. `test_chain_check_accepts_a_segment_with_no_first_event`. Check events 3 to 5. The check passes.
8. `test_chain_check_detects_wrong_link`. Give event 4 the digest of event 2 as `prev_digest`. The check raises CHAIN_BROKEN.

## engine.lease

1. `LeaseKeeper` holds the run ID, the generation and the lease time. Default lease: 30 s. Default beat: 10 s.
2. `heartbeat_once()` calls the store. It returns True when the lease moves.
3. STALE_GENERATION, RUN_NOT_FOUND and any other error set the lost flag.
4. STORE_UNAVAILABLE keeps the flag clear until a full lease time passes with no good beat. The worker measures this time with a monotonic clock. The store clock still decides expiry.
5. `check()` raises STALE_GENERATION when the flag is set. The worker stops.
6. `call(fn, ...)` checks the flag, calls the store method and retries STORE_UNAVAILABLE two times. All engine writes are idempotent. Thus a retry is safe.
   STALE_GENERATION and RUN_NOT_FOUND set the flag. Any other code goes to the caller unchanged.
7. `start()` and `stop()` are idempotent. `stop()` joins the thread. The thread ends at once when the flag is set.

| Class | Function | Goal |
|---|---|---|
| TestLease | `test_heartbeat_moves_the_lease` | Move the lease end by one lease time. |
| TestLease | `test_takeover_sets_lost_flag_and_next_call_raises` | Set the lost flag after a takeover. |
| TestLease | `test_stale_worker_cannot_write_intent` | Refuse the intent of a fenced worker. |
| TestLease | `test_store_unavailable_is_retried_for_an_idempotent_call` | Retry after one STORE_UNAVAILABLE. |
| TestLease | `test_store_unavailable_beyond_retries_raises_and_keeps_lease` | Raise after 3 failures. Keep the flag clear. |
| TestLease | `test_lease_is_lost_when_store_stays_down_for_a_lease_time` | Set the flag after 31 s with no good beat. |
| TestLease | `test_thread_beats_and_stops_cleanly` | Start and stop the thread two times each. |
| TestLease | `test_thread_sets_lost_flag_after_takeover` | Set the flag from the thread. |

1. `test_heartbeat_moves_the_lease`. W1 claims R-TRADE-0042 at 10:00:00 for 30 s. At 10:00:10 it beats. The lease ends at 10:00:40.
2. `test_takeover_sets_lost_flag_and_next_call_raises`. The lease of W1 ends. W2 claims. W1 beats. The beat fails. `check()` raises STALE_GENERATION.
3. `test_stale_worker_cannot_write_intent`. W1 writes an intent for lot 1 after the takeover. The call raises. The log has the same events.
4. `test_store_unavailable_is_retried_for_an_idempotent_call`. The store fails once. The second try returns the run.
5. `test_store_unavailable_beyond_retries_raises_and_keeps_lease`. The store fails 3 times. The call raises STORE_UNAVAILABLE. The flag stays clear.
6. `test_lease_is_lost_when_store_stays_down_for_a_lease_time`. Beats fail at 5 s and 31 s. The second failure sets the flag.
7. `test_thread_beats_and_stops_cleanly`. The thread beats every 10 ms. After 2 beats the test stops it two times. No thread stays.
8. `test_thread_sets_lost_flag_after_takeover`. W2 takes the run. The thread of W1 sets the flag and ends.

## engine.effects

1. `EffectRunner.run_effect(step, safety_class, request, call, reserve_micro_usd)` is the only way to run an effect.
2. No intent, no effect. The runner calls `call(effect_key)` only after `write_intent` commits.
3. The key is `effect_key_for(run_id, segment_start_seq, step)`. With no step, the runner uses `n:0`, `n:1` and so on. The count restarts after `start_segment`.
   Parallel effects need explicit step keys.
4. The runner stores the redacted request with `put_payload`. The request digest is the digest of the request.
   The caller redacts the request before the call.
5. Memo: a key with an accepted result and the same request digest returns the stored result. It calls nothing.
6. Budget admission: the runner reads `get_run` and refuses a reserve above the headroom with BUDGET_EXCEEDED. It writes nothing.
   The store checks the cap again inside `write_intent`. The store decides.
7. The attempt number is the highest attempt plus 1. A retry after an ERROR receipt uses the same key and a new attempt.
8. A call that raises writes an ERROR receipt with the class name. The runner raises the error again.
   A result that the runner cannot store (for example a float) also gives an ERROR receipt. The charge stays.
9. Error codes. Each code that the port can return has one rule.

| Code | Rule |
|---|---|
| STALE_GENERATION, RUN_NOT_FOUND | Set the lost flag. Raise. The worker stops. |
| STORE_UNAVAILABLE | Retry two times. Each handler is idempotent. Then raise. |
| ALREADY_RECORDED (intent) | Read the log again. Return the stored result when the request digest is equal. Else raise. |
| ALREADY_RECORDED (receipt) | Raise. A different receipt exists. |
| BUDGET_EXCEEDED | Raise. No state change. The caller ends or holds the run. |
| OPEN_INTENT | Raise. Recovery resolves the open intent first. |
| PAYLOAD_PURGED, NOT_FOUND | Raise. The result bytes are gone. |
| BAD_ARGUMENT, BAD_DIGEST, BODY_TOO_LARGE, FLOAT_IN_HASHED_BODY | Raise. The caller input is wrong. |
| ILLEGAL_TRANSITION, RECEIPT_WITHOUT_INTENT, PERMISSION_DENIED, other codes | Raise unchanged. |

10. Divergence (plan 2.8 step 7). A recorded key with a different request digest checks the rest of the segment.
    An external write with a receipt later, and no CONTINUE decision for the key: `mark_review` with SEGMENT_DIVERGED. The runner raises SEGMENT_DIVERGED.
    Otherwise the runner writes NOTE `engine.superseded` with the keys from this key on, and runs live.
    Each superseded key gets a new step name with the suffix `~g<n>`. The number `<n>` is the generation of the NOTE in the fold.
    A new runner at generation 3 derives the same new key as generation 2 and gets a memo hit. A new attempt on the old key gives ALREADY_RECORDED.
    The same step twice in one segment with a new request gives BAD_ARGUMENT with the key (ENG-6).
    A later LOCAL_WRITE receipt stops a supersede, as a later external write does (ENG-8). The orch changes plan text 2.8 to match.

| Class | Function | Goal |
|---|---|---|
| TestEffects | `test_intent_commits_before_the_call` | Write the intent before the broker call. |
| TestEffects | `test_same_key_returns_the_stored_receipt` | Return the memo for the same key. |
| TestEffects | `test_memo_after_crash_returns_the_recorded_result` | Return the memo to a new worker. |
| TestEffects | `test_ordinal_keys_are_distinct_and_restart_after_checkpoint` | Give distinct ordinal keys. |
| TestEffects | `test_stale_worker_makes_no_broker_call` | Make no call after a takeover. |
| TestEffects | `test_budget_cap_refuses_before_intent_and_call` | Refuse a reserve above the headroom. |
| TestEffects | `test_store_refuses_budget_when_precheck_is_bypassed` | Let the store refuse a reserve over the cap. |
| TestEffects | `test_failed_call_writes_error_receipt_and_retry_is_attempt_2` | Retry after an ERROR receipt. |
| TestEffects | `test_float_in_result_writes_error_receipt_with_charge` | Keep the charge of an unusable result. |
| TestEffects | `test_store_unavailable_on_receipt_is_retried` | Retry the receipt write once. |
| TestEffects | `test_already_recorded_intent_returns_the_recorded_result` | Return the stored result on a repeat. |
| TestDivergence | `test_divergent_request_before_a_booking_needs_review` | Hold the run with SEGMENT_DIVERGED. |
| TestDivergence | `test_divergent_request_before_reads_only_supersedes_and_goes_live` | Flag later receipts and run live. |
| TestDivergence | `test_continue_decision_allows_the_divergent_replay` | Run live after a CONTINUE decision. |

1. `test_intent_commits_before_the_call`. Book lot 1 of B-77. When the broker call runs, the last event is EFFECT_INTENT. After the call the last event is EFFECT_RECEIPT.
2. `test_same_key_returns_the_stored_receipt`. Book lot 1 with step `lot-1` two times. The broker gets one call. Both results are equal.
3. `test_memo_after_crash_returns_the_recorded_result`. W1 books lot 1 and stops. W2 claims and runs lot 1 again. W2 makes no broker call.
4. `test_ordinal_keys_are_distinct_and_restart_after_checkpoint`. Two effects with no step get two keys. After a checkpoint at seq 9 the new key differs.
5. `test_stale_worker_makes_no_broker_call`. W2 claims after the lease of W1 ends. W1 books lot 1. The call raises STALE_GENERATION. The broker gets no call.
6. `test_budget_cap_refuses_before_intent_and_call`. Cap 100,000 micro-USD. A call reserves 60,000 and charges 30,000. A second reserve of 80,000 raises BUDGET_EXCEEDED. The log has no new event.
7. `test_store_refuses_budget_when_precheck_is_bypassed`. The headroom check returns a large value. The store holds 60,000 already. The store raises BUDGET_EXCEEDED. The broker gets no call.
8. `test_failed_call_writes_error_receipt_and_retry_is_attempt_2`. The call raises a timeout. The receipt is ERROR. A second run gives attempt 2 with an OK receipt.
9. `test_float_in_result_writes_error_receipt_with_charge`. A model reply holds 1.5 and charges 20,000. The runner raises FLOAT_IN_HASHED_BODY. The receipt is ERROR with charge 20,000.
10. `test_store_unavailable_on_receipt_is_retried`. The store fails once at the receipt. The log has one receipt.
11. `test_already_recorded_intent_returns_the_recorded_result`. A second runner repeats lot 1. It gets the stored result. The broker gets one call.
12. `test_divergent_request_before_a_booking_needs_review`. Rule R-7 changes after the crash. A booking comes later. The run is NEEDS_REVIEW with SEGMENT_DIVERGED.
13. `test_divergent_request_before_reads_only_supersedes_and_goes_live`. Rule R-7 changes. Only a read comes later. The fold shows both keys superseded. The call runs live.
14. `test_continue_decision_allows_the_divergent_replay`. Operator O-7 resolves with CONTINUE. The next worker runs the rule live.

## engine.unknown

`resolve_open_intents(lease, view, policy, reconciler)` applies plan 2.9 to each open intent of the fold. It runs in intent order.
It stops at the first intent that needs review. The store allows one NEEDS_REVIEW at a time.

| Class | Default rule | With `hold` in the policy | Review code |
|---|---|---|---|
| MODEL_CALL | If the headroom is at least the reserve: resolve HELD_UNKNOWN. The reserve stays held in full. The runner retries with a new attempt. If not: review. | Review. The intent stays open. | MODEL_CALL_UNKNOWN |
| PURE_READ, LOCAL_WRITE | Resolve NOT_HAPPENED. The effect runs again. | `hold` is ignored. Review is not an option. | none |
| EXTERNAL_IDEMPOTENT | Resolve NOT_HAPPENED. The retry keeps the same effect key. | Review. | EFFECT_OUTCOME_UNKNOWN |
| EXTERNAL_UNSAFE | Probe. FOUND: resolve HAPPENED with the probe result. NOT_FOUND: resolve NOT_HAPPENED. UNKNOWN, an error or no probe: review. | Review. | EFFECT_OUTCOME_UNKNOWN |

1. A model call with no room for a retry stays an open intent. The operator then settles it with CHARGED or NOT_CHARGED.
   A settled attempt is needed, because the store applies an operator decision only to an open intent.
2. A key with a CONTINUE decision ignores `hold`. The next recovery runs it again. An unsafe write with CONTINUE runs again with no probe.
3. The engine writes its own resolutions with the actor `agencovery-engine`. The store records the actor.
   After a CONTINUE decision the next resolution of that key uses the actor of the operator who gave the decision (ENG-10).
   Thus the audit shows who allowed the unsafe retry.
4. `resolve_review` checks that the actor is not the requester or the agent principal (PERMISSION_DENIED). It finds the `review_seq` when the caller gives none.
   The caller should send `review_seq` for a safe repeat. A result object goes through `put_payload`.
   Other codes (ALREADY_RECORDED, ILLEGAL_TRANSITION, BAD_ARGUMENT, NOT_FOUND) go to the caller. STORE_UNAVAILABLE is retried two times.
5. A repeat of each handler is safe. A resolved effect is not open. A repeat of `resolve_review` with the same `review_seq` returns the first event.

| Class | Function | Goal |
|---|---|---|
| TestUnknownRule | `test_model_call_counts_reserve_and_retries` | Count the unknown call at its reserve and retry once. |
| TestUnknownRule | `test_hold_policy_model_call_needs_review` | Hold the run with policy hold. |
| TestUnknownRule | `test_model_call_without_budget_for_retry_needs_review` | Hold the run when the budget refuses the retry. |
| TestUnknownRule | `test_idempotent_booking_retries_with_the_same_key` | Keep one booking after the retry. |
| TestUnknownRule | `test_hold_policy_idempotent_needs_review` | Hold an idempotent write with policy hold. |
| TestUnknownRule | `test_read_and_local_write_run_again` | Run a read and a local write again. |
| TestUnknownRule | `test_unsafe_write_uses_the_probe_result_as_receipt` | Use the probe result as the receipt. |
| TestUnknownRule | `test_unsafe_write_not_found_runs_again` | Run again when the probe finds nothing. |
| TestUnknownRule | `test_unsafe_write_without_answer_needs_review` | Hold the run for UNKNOWN or no probe. |
| TestUnknownRule | `test_stale_worker_cannot_resolve` | Refuse a resolution from a fenced worker. |
| TestUnknownRule | `test_repeat_of_resolution_is_idempotent` | Write one EFFECT_RESOLVED event for two calls. |
| TestReview | `test_requester_and_principal_cannot_resolve_own_review` | Refuse the requester and the agent principal. |
| TestReview | `test_happened_records_result_and_continues` | Continue with the result of the operator. |
| TestReview | `test_repeat_of_resolution_returns_first_event` | Return the first event for a repeat. |
| TestReview | `test_different_decision_after_resolution_is_refused` | Refuse a second, different decision. |
| TestReview | `test_stop_ends_the_run` | End the run with OPERATOR_STOP. |
| TestReview | `test_continue_lets_the_next_recovery_retry_a_held_effect` | Ignore `hold` after CONTINUE. |
| TestReview | `test_review_of_unknown_key_is_not_found` | Raise NOT_FOUND for a key with no review. |
| TestReview | `test_model_call_not_charged_releases_the_reserve` | Release 40,000 micro-USD. |

1. `test_model_call_counts_reserve_and_retries`. W1 crashes in a model call that reserves 40,000. W2 resolves HELD_UNKNOWN. The run still holds 40,000. The retry is attempt 2 and charges 25,000. Totals: held 40,000, charged 25,000.
2. `test_hold_policy_model_call_needs_review`. With policy hold the run is NEEDS_REVIEW with MODEL_CALL_UNKNOWN. The intent stays open.
3. `test_model_call_without_budget_for_retry_needs_review`. Cap 60,000. The unknown call holds 40,000. A retry needs 40,000. The run is NEEDS_REVIEW.
4. `test_idempotent_booking_retries_with_the_same_key`. Crash before the receipt of lot 1. Resolve NOT_HAPPENED. The retry has attempt 2 and the same key. The broker has one booking.
5. `test_hold_policy_idempotent_needs_review`. Policy hold for EXTERNAL_IDEMPOTENT gives EFFECT_OUTCOME_UNKNOWN.
6. `test_read_and_local_write_run_again`. Crash in a read or in the write of `booking.md`. Both resolve NOT_HAPPENED and release the reserve.
7. `test_unsafe_write_uses_the_probe_result_as_receipt`. Email E-9 has no receipt. The probe finds it. The memo holds the probe result.
8. `test_unsafe_write_not_found_runs_again`. The probe finds nothing. The decision is NOT_HAPPENED.
9. `test_unsafe_write_without_answer_needs_review`. The probe says UNKNOWN, or no probe exists. The run is NEEDS_REVIEW.
10. `test_stale_worker_cannot_resolve`. Generation 1 resolves after generation 2 claimed. The call raises STALE_GENERATION. The effect stays open.
11. `test_repeat_of_resolution_is_idempotent`. Resolve two times. The log has one EFFECT_RESOLVED event.
12. `test_requester_and_principal_cannot_resolve_own_review`. U-ANA and agent-trade get PERMISSION_DENIED. The run stays in NEEDS_REVIEW.
13. `test_happened_records_result_and_continues`. O-7 says E-9 was sent. The run is PENDING. The next claim has the result in the memo.
14. `test_repeat_of_resolution_returns_first_event`. O-7 sends the same call twice. Both calls return the same event.
15. `test_different_decision_after_resolution_is_refused`. O-7 says NOT_HAPPENED, then HAPPENED. The second call raises ALREADY_RECORDED.
16. `test_stop_ends_the_run`. O-7 stops the run. It is FAILED with OPERATOR_STOP.
17. `test_continue_lets_the_next_recovery_retry_a_held_effect`. O-7 says CONTINUE. The next recovery resolves the booking NOT_HAPPENED with no review.
18. `test_review_of_unknown_key_is_not_found`. A key with no NEEDS_REVIEW event raises NOT_FOUND.
19. `test_model_call_not_charged_releases_the_reserve`. O-7 says NOT_CHARGED. Held and charged totals are 0.
- Test `test_call_with_wrong_result_type_writes_error_receipt` (class TestEffects): the broker call returns the number 5. The runner writes an ERROR receipt and raises BAD_ARGUMENT.

## engine.recovery

`recover(store, ...)` claims one run and brings it to RUNNING, to a wait state or to an end state. It returns None when no run fits.
It returns a `RecoveryResult` with the run view, the lease keeper, the effect runner, the state payload and a `restored` flag.
The caller starts the lease keeper with `with result.lease:`.
The store claim has no tenant filter. Thus `recover` uses `claim.run.tenant` for the lease and for each later call. The `tenant` argument does not change this (ENG-3).

Steps (plan 2.8):
1. `claim`. The store adds 1 to the generation. It handles the lease expiry, the resume limit and the recovery-off rule.
   A run at the resume limit ends as FAILED RESUME_LIMIT inside the claim. A run with recovery off stays for the sweep.
2. A first claim (state RUNNING) starts fresh. There is no restore and no RESUMED event.
3. A run with `cancel_requested` ends as CANCELLED with no code.
4. Chain check: `check_chain` on the events from the last checkpoint, then `verify_chain`. CHAIN_BROKEN ends the run as FAILED CHAIN_BROKEN.
5. Restore: get the state payload and check its SHA-256. Call `Snapshotter.restore(blob_digest, workspace)`. Compare the workspace digest.
6. Every refusal writes RESTORE_FAILED and ends the run. There is no fallback to an older checkpoint.

| Failure | End state | Code |
|---|---|---|
| State payload missing or purged | LOST | SNAPSHOT_MISSING |
| Blob missing (BLOB_NOT_FOUND or SNAPSHOT_MISSING from the snapshotter) | LOST | SNAPSHOT_MISSING |
| State payload digest wrong, workspace digest wrong, RESTORE_DIGEST_MISMATCH | FAILED | RESTORE_DIGEST_MISMATCH |
| SNAPSHOT_PATH_INVALID from the snapshotter | FAILED | SNAPSHOT_PATH_INVALID |
| Chain broken | FAILED | CHAIN_BROKEN |
| Other codes (STORE_UNAVAILABLE after retries, BAD_ARGUMENT, STALE_GENERATION) | none | Raise. The lease ends. The next claim retries. |

7. RESTORED event: checkpoint seq, blob digest, workspace digest.
8. Unknown rule (engine.unknown) on each open intent. A review stops the recovery with the run in NEEDS_REVIEW and no runner.
9. RESUMED event. The store moves the run to RUNNING. The runner gets the memo from a new fold.
10. A checkpoint with a blob and no snapshotter or workspace gives BAD_ARGUMENT after the claim.
    The caller must give both. The lease ends and the next claim retries.
11. Divergence runs in the effect runner (engine.effects item 10).

| Class | Function | Goal |
|---|---|---|
| TestRecovery | `test_first_claim_starts_fresh` | Start a new run with no restore. |
| TestRecovery | `test_claim_of_other_code_revision_gives_none` | Leave a run of rev-a1 for a rev-a1 worker. |
| TestRecovery | `test_crash_between_checkpoints_resumes_with_recorded_results` | Resume with no second booking. |
| TestRecovery | `test_local_write_runs_again_on_restored_workspace` | Write `booking.md` again after a restore. |
| TestRecovery | `test_resume_limit_ends_failed` | End FAILED RESUME_LIMIT. |
| TestRecovery | `test_recovery_off_is_not_claimed` | Leave a recovery-off run for the sweep. |
| TestRecovery | `test_cancel_requested_run_ends_cancelled` | End CANCELLED instead of a resume. |
| TestRecovery | `test_restore_failures_end_in_explicit_state` | End LOST or FAILED with a code (4 cases). |
| TestRecovery | `test_workspace_digest_mismatch_ends_failed` | End FAILED when the workspace digest differs. |
| TestRecovery | `test_purged_state_payload_ends_lost` | End LOST when the state payload is gone. |
| TestRecovery | `test_changed_event_ends_failed_chain_broken` | End FAILED CHAIN_BROKEN. |
| TestRecovery | `test_open_intent_unresolved_gives_needs_review` | Stop in NEEDS_REVIEW. |
| TestRecovery | `test_open_intent_resolved_by_rule_resumes` | Resume after rule M. |
| TestRecovery | `test_every_crashed_run_ends_in_explicit_state` | End a run that crashes 5 times. |
| TestRecovery | `test_stale_worker_cannot_continue_after_recovery` | Fence the old worker. |

1. `test_first_claim_starts_fresh`. W1 claims B-77. The run is RUNNING. The log has no RESUMED event.
2. `test_claim_of_other_code_revision_gives_none`. A worker of rev-b2 gets no run that needs rev-a1.
3. `test_crash_between_checkpoints_resumes_with_recorded_results`. W1 books lot 1, checkpoints C1, books lot 2 and dies. W2 restores `booking.md`. W2 runs lot 2 again and gets the memo. The broker has 2 bookings.
4. `test_local_write_runs_again_on_restored_workspace`. W1 crashes in the write of `booking.md`. W2 sees the text of C1. W2 writes the new text.
5. `test_resume_limit_ends_failed`. With `max_resumes` 2 the third loss of the worker ends the run as FAILED RESUME_LIMIT.
6. `test_recovery_off_is_not_claimed`. The lease ends. W2 gets no run. The run stays RUNNING until the sweep.
7. `test_cancel_requested_run_ends_cancelled`. U-ANA cancels. O-7 continues a review. W2 claims. The run ends CANCELLED.
8. `test_restore_failures_end_in_explicit_state`. The snapshotter raises a code. The run ends with the state and code of the table.
9. `test_workspace_digest_mismatch_ends_failed`. The snapshotter returns another digest. The run ends FAILED RESTORE_DIGEST_MISMATCH.
10. `test_purged_state_payload_ends_lost`. The state payload is gone. The run ends LOST SNAPSHOT_MISSING.
11. `test_changed_event_ends_failed_chain_broken`. A test changes the reserve in the stored log. W2 ends the run FAILED CHAIN_BROKEN.
12. `test_open_intent_unresolved_gives_needs_review`. Email E-9 crashed with no probe. The run waits with EFFECT_OUTCOME_UNKNOWN. There is no runner.
13. `test_open_intent_resolved_by_rule_resumes`. A model call of 40,000 crashed. The run resumes RUNNING. It holds 40,000.
14. `test_every_crashed_run_ends_in_explicit_state`. Five losses with `max_resumes` 3. The run ends FAILED RESUME_LIMIT.
15. `test_stale_worker_cannot_continue_after_recovery`. W1 writes an intent after W2 recovered. The call raises STALE_GENERATION.

## engine.effects: LOCAL_WRITE replay (added with engine.checkpoint)

1. A LOCAL_WRITE effect with a receipt runs again after a restore. The workspace comes from an older checkpoint and has no trace of the write.
2. The runner calls `call(effect_key)` again and writes no new event. It returns the recorded result with `memo_hit` True.
3. Test `test_local_write_with_receipt_runs_again_with_no_new_event` (class TestEffects). W1 writes `booking.md` with a receipt. W2 runs the write again. The call count is 2. The log has no new event.

## engine.checkpoint

1. `Checkpointer.take(state)` writes a checkpoint at a safe point. It refuses with OPEN_INTENT when an intent has no receipt. It checks this before it saves the blob.
2. Order: state payload, then the snapshot blob, then the checkpoint row. A crash between the blob and the row leaves an orphan blob. The sweep removes it after the grace time.
3. The engine takes a new snapshot only when a LOCAL_WRITE effect ran after the last checkpoint, or when no blob exists. Else the record reuses the blob and the workspace digest of the last checkpoint.
4. Policy: `CheckpointPolicy(every_effects=10, after_external_write=True)`. `due()` says when to checkpoint. The adapter can change the policy.
   `due()` and `take()` count the receipts in the events since the last checkpoint (ENG-4). A call of `note(class)` is optional and adds to the count.
   Thus a LOCAL_WRITE with no `note` call still gives a new snapshot.
5. A second `take` with the same state and no event after the last checkpoint returns the stored record. This makes a retry safe.
6. After a checkpoint the runner starts a new segment. The effect keys use the seq of the checkpoint. The ordinal counter restarts at 0.
7. The pins digest is the digest of the pins of the run.
8. Codes: OPEN_INTENT (raise), STALE_GENERATION (flag set, raise), STORE_UNAVAILABLE (retry two times, then raise), PAYLOAD_PURGED and NOT_FOUND (raise).

| Class | Function | Goal |
|---|---|---|
| TestCheckpoint | `test_checkpoint_refused_with_open_intent_and_no_blob` | Refuse a checkpoint with an open intent. |
| TestCheckpoint | `test_checkpoint_records_state_blob_and_pins` | Store state, blob and pins digest. |
| TestCheckpoint | `test_new_segment_gives_new_keys` | Change the keys after a checkpoint. |
| TestCheckpoint | `test_snapshot_only_after_a_local_write` | Save a blob only after a local write. |
| TestCheckpoint | `test_repeat_of_checkpoint_is_idempotent` | Write one checkpoint for two calls. |
| TestCheckpoint | `test_policy_after_external_write_and_after_ten_effects` | Follow the default policy. |
| TestCheckpoint | `test_checkpoint_without_snapshotter_has_no_blob` | Allow a run with no workspace. |
| TestCheckpoint | `test_stale_worker_checkpoint_is_refused` | Fence a stale checkpoint. |
| TestCheckpoint | `test_crash_between_blob_and_row_leaves_orphan_blob` | Show the orphan blob. |

1. `test_checkpoint_refused_with_open_intent_and_no_blob`. Lot 2 has an intent and no receipt. The checkpoint raises OPEN_INTENT. The blob store stays empty.
2. `test_checkpoint_records_state_blob_and_pins`. Checkpoint `{"turn": 2}` after lot 1. The record holds the state digest, a blob in the store and the pins digest of `{"model": "m-1"}`.
3. `test_new_segment_gives_new_keys`. Step `lot-1` has one key before C1 and another after it.
4. `test_snapshot_only_after_a_local_write`. C1 saves a blob. A booking follows. C2 reuses the blob. A write of `booking.md` follows. C3 saves a new blob.
5. `test_repeat_of_checkpoint_is_idempotent`. Two calls with the same state give the same record. The log has one CHECKPOINT event.
6. `test_policy_after_external_write_and_after_ten_effects`. Nine reads are not due. The tenth read is due. After a checkpoint a booking is due at once.
7. `test_checkpoint_without_snapshotter_has_no_blob`. A run with no folder has no blob digest.
8. `test_stale_worker_checkpoint_is_refused`. W2 claims. W1 checkpoints. The call raises STALE_GENERATION.
9. `test_crash_between_blob_and_row_leaves_orphan_blob`. The store fails 3 times at the row. The blob exists. The log has no CHECKPOINT event.

## engine.sweep

`sweep(store, now=..., runs=..., blobs=..., candidates=..., grace_seconds=3600, complete=False, sample=100)` returns a `SweepReport`.

1. Expired runs. It calls `store.sweep()`. The store moves each expired run: CANCELLED with a cancel request, LOST RECOVERY_OFF with recovery off,
   FAILED RESUME_LIMIT at the limit, else PENDING with `wait_code` LEASE_EXPIRED. A second sweep changes nothing.
2. Orphan blobs. The caller gives `candidates` (digest and creation time) and the list `runs` of (tenant, run ID).
   A blob is an orphan when no CHECKPOINT event of any listed run names it and it is older than the grace time.
   The sweep calls `BlobStore.delete(digest, actor, reason)`. The blob store writes the audit row.
   A BLOB_NOT_FOUND on delete goes to `missing_blobs`, not to `deleted_blobs`. Thus a repeat is safe and the report is exact (ENG-9).
   The sweep deletes no blob unless the caller passes `complete=True` (ENG-5). The default is False and all candidates stay.
   Risk: with `complete=True` and a partial `runs` list, the sweep deletes the snapshot of each run that is not in the list. The next recovery of that run ends LOST.
   The caller must state that the list holds all runs of the store. The `RunStore` port has no list method (contract v1 item, OI-35).
   Candidates with no `runs` give BAD_ARGUMENT. A missing run list could delete a live blob.
3. Projection check. The sweep folds all events of each listed run, over all segments, and compares the result with `read_effects`.
   It compares state, outcome, decision, reservation, reserve and charge. It lists each difference as `run:key:attempt:field`.
   `DATA_QUALITY` is not a v0.1 event kind. Thus the sweep reports the difference and writes no event.
4. Open intents in ended runs. The report lists (run ID, count).
5. The `RunStore` port has no method to list runs. The `BlobStore` port has no method to list blobs. The caller gives both lists.
   See the request message `i2-001-orch-request.md`.

| Class | Function | Goal |
|---|---|---|
| TestSweepRuns | `test_expired_run_goes_to_pending_and_next_claim_resumes_it` | Move an expired run to PENDING. |
| TestSweepRuns | `test_repeat_of_sweep_changes_nothing` | Make the sweep idempotent. |
| TestSweepRuns | `test_recovery_off_ends_lost` | End a recovery-off run LOST. |
| TestSweepRuns | `test_run_at_resume_limit_ends_failed` | End a run at the limit FAILED. |
| TestSweepRuns | `test_cancelled_run_with_expired_lease_ends_cancelled` | End a cancelled run CANCELLED. |
| TestSweepRuns | `test_live_lease_is_not_swept` | Leave a live lease alone. |
| TestSweepBlobs | `test_orphan_blob_deleted_after_grace_with_audit` | Delete an old orphan blob with audit. |
| TestSweepBlobs | `test_young_orphan_blob_is_kept` | Keep a blob inside the grace time. |
| TestSweepBlobs | `test_repeat_of_blob_sweep_is_idempotent` | Repeat the blob sweep safely. |
| TestSweepBlobs | `test_candidates_without_run_list_are_refused` | Refuse candidates with no run list. |
| TestSweepProjection | `test_clean_projection_across_segments_has_no_mismatch` | Find no mismatch in a clean run. |
| TestSweepProjection | `test_changed_effect_row_is_reported` | Report a changed row. |
| TestSweepProjection | `test_open_intent_in_ended_run_is_reported` | Report an open intent in an ended run. |

1. `test_expired_run_goes_to_pending_and_next_claim_resumes_it`. W1 dies. The sweep returns R-TRADE-0042. The run is PENDING with LEASE_EXPIRED. W2 claims and `resume_count` is 1.
2. `test_repeat_of_sweep_changes_nothing`. A second sweep returns no run and adds no event.
3. `test_recovery_off_ends_lost`. Recovery is off for the run. It ends LOST with RECOVERY_OFF.
4. `test_run_at_resume_limit_ends_failed`. With `max_resumes` 0 the run ends FAILED with RESUME_LIMIT.
5. `test_cancelled_run_with_expired_lease_ends_cancelled`. U-ANA cancels. W1 dies. The run ends CANCELLED.
6. `test_live_lease_is_not_swept`. W1 beats at 20 s. At 31 s the sweep returns no run.
7. `test_orphan_blob_deleted_after_grace_with_audit`. B2 is 2 hours old and has no checkpoint. The sweep deletes B2 and keeps B1. The audit row has the actor and reason.
8. `test_young_orphan_blob_is_kept`. B2 is 5 minutes old. The sweep keeps it.
9. `test_repeat_of_blob_sweep_is_idempotent`. The first sweep lists B2 as deleted. The second sweep lists B2 as missing. The audit has one row.
10. `test_candidates_without_run_list_are_refused`. A call with candidates and no run list raises BAD_ARGUMENT. The blob stays.
11. `test_clean_projection_across_segments_has_no_mismatch`. Lot 1 before C1 and lot 2 after C1 give no mismatch.
12. `test_changed_effect_row_is_reported`. A test sets the charge of lot 1 to 7. The report names `charged_micro_usd`.
13. `test_open_intent_in_ended_run_is_reported`. Lot 1 is open when the run ends FAILED. The report lists the run with 1 intent.

## engine.fixes (review round rev-014)

| Class | Function | Goal |
|---|---|---|
| TestSupersede | `test_supersede_at_g2_then_crash_gives_memo_hit_at_g3` | Derive the same new key at generation 3. |
| TestSupersede | `test_same_step_twice_with_new_request_gives_bad_argument` | Refuse a repeated step with a new request. |
| TestTenantScope | `test_recover_uses_the_tenant_of_the_claimed_run` | Use the tenant of the claimed run. |
| TestHoldClasses | `test_hold_is_ignored_for_a_local_write_and_a_read` | Ignore `hold` for reads and local writes. |
| TestOperatorActor | `test_continue_after_unknown_unsafe_effect_writes_the_operator_actor` | Name the operator in the resolution. |
| TestCheckpointDerivedFlags | `test_local_write_and_booking_count_without_a_manual_note` | Count effects with no `note` call. |
| TestSweepBlobs | `test_partial_run_list_deletes_no_blob` | Keep all blobs when `complete` is False. |

1. `test_supersede_at_g2_then_crash_gives_memo_hit_at_g3`. G1 reads R-7 rev 1. G2 reads rev 2 and dies. G3 reads rev 2 and makes no call.
2. `test_same_step_twice_with_new_request_gives_bad_argument`. Step `rule` runs with rev 1 and then with rev 2. The second call raises BAD_ARGUMENT.
3. `test_recover_uses_the_tenant_of_the_claimed_run`. Run B-81 belongs to T-BETA. A call with T-ACME gets a lease for T-BETA.
4. `test_hold_is_ignored_for_a_local_write_and_a_read`. Policy hold lists the class. The open intent resolves NOT_HAPPENED with no review.
5. `test_continue_after_unknown_unsafe_effect_writes_the_operator_actor`. Email E-9 is open with no probe. O-7 says CONTINUE. The resolution names O-7.
6. `test_local_write_and_booking_count_without_a_manual_note`. After C1 a booking is due. A write of `booking.md` gives a new blob at C2. No `note` call.
7. `test_partial_run_list_deletes_no_blob`. The run list is empty and `complete` is False. Both blobs stay and the audit is empty.
