# Contract cases of the store

The tester owns this file. Each row is one test function. The sample walkthrough is the `# Sample:` comment in the function.

Status: PASS runs and passes. WAITS marks an xfail case with the stated reason. The engine case of rev-005 section 4 waits (see Cases that wait). The other cases run.

The tag `agc-contract-v0` freezes the expected result of each contract case. The tester can add cases for frozen rules. A changed expected result needs a contract change. The harness protocol, the tamper hooks and the fake clock are not frozen.

| Class | Function | Goal | Status |
|---|---|---|---|
| StateContract | test_illegal_transition_refused | Refuse an end state change. | PASS |
| StateContract | test_every_run_ends_in_explicit_state | End a recovery-off run as LOST with a code. | PASS |
| StateContract | test_every_run_ends_in_explicit_state_with_recovery_on | Move an expired recovery-on run to PENDING. | PASS |
| StateContract | test_sweep_moves_expired_run_to_pending_with_code | Sweep gives PENDING and LEASE_EXPIRED. | PASS |
| StateContract | test_sweep_ends_expired_run_at_resume_limit_failed | Sweep ends the run at the limit as FAILED. | PASS |
| StateContract | test_swept_run_is_claimed_as_recovering | Claim a swept run as RECOVERING. | PASS |
| StateContract | test_end_succeeded_refused_with_open_intent | Refuse SUCCEEDED with an open intent. | PASS |
| StateContract | test_end_failed_keeps_open_reserve_as_held_unknown | Keep the open reserve as HELD_UNKNOWN. | PASS |
| StateContract | test_create_run_refuses_other_spec_for_same_request_key | Refuse a second spec for one key. | PASS |
| StateContract | test_create_run_validates_arguments | Refuse a bad digest and a negative cap. | PASS |
| ClaimContract | test_concurrent_claim_gives_one_owner | One owner for 8 claims. | PASS |
| ClaimContract | test_double_resume_gives_one_generation | One RECOVERING claim. | PASS |
| ClaimContract | test_claim_uses_store_clock_not_worker_clock | Ignore the worker clock. | PASS |
| ClaimContract | test_claim_skips_run_of_other_code_revision | Skip another code revision. | PASS |
| ClaimContract | test_resume_limit_ends_failed | End FAILED at the resume limit. | PASS |
| ClaimContract | test_claim_refuses_zero_lease | Refuse a lease of 0 s. | PASS |
| ClaimContract | test_claim_refuses_empty_code_revisions_and_text | Refuse [] and one text as code_revisions. Accept a tuple. | PASS |
| FenceContract | test_stale_generation_cannot_append | Fence a NOTE of an old generation. | PASS |
| FenceContract | test_stale_generation_cannot_write_intent | Fence an intent of an old generation. | PASS |
| FenceContract | test_stale_writer_end_gets_stale_generation | Fence an `end` of an old generation. | PASS |
| FenceContract | test_stale_writer_end_on_ended_run_gets_stale_generation | Fence an old `end` on an ended run. | PASS |
| FenceContract | test_end_of_ended_run_with_current_generation_is_stale | Refuse a different end of an ended run with STALE_GENERATION. | PASS |
| EffectContract | test_receipt_requires_matching_intent | Refuse a receipt with no intent. | PASS |
| EffectContract | test_checkpoint_refused_with_open_intent | Refuse a checkpoint with an open intent. | PASS |
| EffectContract | test_checkpoint_allowed_after_receipt | Permit a checkpoint after a receipt. | PASS |
| EffectContract | test_new_attempt_refused_after_ok_receipt | Refuse attempt 2 after an OK receipt. | PASS |
| EffectContract | test_new_attempt_refused_after_happened_resolution | Refuse attempt 2 after HAPPENED. | PASS |
| EffectContract | test_new_attempt_refused_while_earlier_attempt_open | Refuse attempt 2 while attempt 1 is open. | PASS |
| EffectContract | test_attempt_number_gap_refused | Refuse a gap in attempt numbers. | PASS |
| EffectContract | test_attempt_safety_class_change_refused | Refuse another safety class. | PASS |
| EffectContract | test_new_attempt_allowed_after_error_receipt | Permit a retry after ERROR. | PASS |
| EffectContract | test_new_attempt_allowed_after_held_unknown | Permit a retry after HELD_UNKNOWN. | PASS |
| EffectContract | test_different_receipt_for_same_attempt_is_already_recorded | Refuse an ERROR receipt after an OK receipt with ALREADY_RECORDED. | PASS |
| EffectContract | test_identical_receipt_replay_returns_old_event | Add no event for an equal receipt. | PASS |
| EffectContract | test_late_receipt_after_held_unknown_already_recorded | Refuse a late receipt with ALREADY_RECORDED. | PASS |
| EffectContract | test_receipt_charge_above_reserve_flagged | Flag a charge above the reserve. | PASS |
| EffectContract | test_engine_event_unknown_kind_refused | Refuse an unknown engine kind. | PASS |
| EffectContract | test_engine_event_body_size_limit | Refuse an engine body above 4 KiB. | PASS |
| EffectContract | test_receipt_refuses_bad_result_digest | Refuse a bad result digest. | PASS |
| EffectContract | test_effect_key_must_be_digest | Refuse a raw effect key. | PASS |
| EffectContract | test_receipt_body_has_usage_field | Store usage in the receipt. | PASS |
| CancelContract | test_cancel_of_pending_run_ends_cancelled | Cancel a PENDING run. | PASS |
| CancelContract | test_cancel_ends_run_in_needs_review | First cancel of a NEEDS_REVIEW run ends it as CANCELLED. | PASS |
| CancelContract | test_cancel_of_ended_run_appends_no_event | Cancel of an ended run gives ILLEGAL_TRANSITION. The STOP actor stays in REVIEW_RESOLVED. | PASS |
| PayloadContract | test_payload_scoped_by_tenant | Hide a payload from another tenant. | PASS |
| PayloadContract | test_purge_keeps_payload_shared_with_live_run | Keep a payload that a live run uses. | PASS |
| PayloadContract | test_purge_removes_shared_payload_after_last_run_ends | Remove it after the last run. | PASS |
| PayloadContract | test_purge_refuses_empty_reason | Refuse an empty purge reason (m-43). | PASS |
| PayloadContract | test_each_purge_appends_one_purged_event | Append one PAYLOAD_PURGED event for each purge (m-43). | PASS |
| ReviewContract | test_happened_resolution_stores_result_digest | Store the HAPPENED result digest. | PASS |
| ReviewContract | test_happened_without_result_refused | Refuse HAPPENED with no result. | PASS |
| ReviewContract | test_resolve_review_refuses_empty_actor | Refuse an empty actor. | PASS |
| ReviewContract | test_resolve_review_refuses_key_not_under_review | Refuse another key. | PASS |
| ReviewContract | test_resolve_review_to_pending_wait_code | Clear wait_code after CONTINUE moves the run to PENDING. | PASS |
| ReviewContract | test_resolve_review_stop_ends_failed_without_wait_code | End FAILED with no wait_code after STOP. | PASS |
| ReviewContract | test_resolve_review_stop_state_must_be_failed_or_cancelled | Refuse stop_state RUNNING for CONTINUE, STOP and HAPPENED (m-44). | PASS |
| TenantContract | test_run_methods_refuse_other_tenant | Refuse 6 calls of another tenant. | PASS |
| TenantContract | test_wrong_tenant_cannot_cancel_run | Refuse a cancel of another tenant. | PASS |
| LogContract | test_hash_chain_detects_changed_event | Detect a changed body. | PASS |
| LogContract | test_hash_chain_detects_changed_version | Detect a changed `v`. | PASS |
| LogContract | test_hash_chain_detects_deleted_last_event | Detect a deleted last event. | PASS |
| RepeatContract | test_intent_repeat_with_other_reserve_already_recorded | Refuse an intent repeat with another reserve. | PASS |
| RepeatContract | test_intent_repeat_with_other_payload_digest_already_recorded | Refuse an intent repeat with another payload digest. | PASS |
| RepeatContract | test_create_run_repeat_with_other_fields_already_recorded | Refuse a run repeat with another pin, cap, actor, policy or limit. | PASS |
| RepeatContract | test_receipt_repeat_with_one_changed_field_already_recorded | Refuse a receipt repeat with one changed field. | PASS |
| RepeatContract | test_receipt_repeat_usage_none_equals_empty | Treat usage None and {} as equal. | PASS |
| RepeatContract | test_resolved_repeat_returns_event_and_other_actor_refused | Return the stored resolution. Refuse another actor. | PASS |
| RepeatContract | test_resolve_review_identical_repeat_returns_event | Return the stored review event for an equal repeat. | PASS |
| RepeatContract | test_resolve_review_repeat_with_other_actor_already_recorded | Refuse a review repeat by another actor. | PASS |
| RepeatContract | test_cancel_repeat_same_actor_returns_event | Return the first CANCEL_REQUESTED event. Refuse another actor. | PASS |
| RepeatContract | test_cancel_repeat_on_cancelled_run_returns_first_event | Return the first CANCEL_REQUESTED event for a repeat on a CANCELLED run. | PASS |
| RepeatContract | test_cancel_identical_repeat_returns_first_event_in_each_state | Return the first CANCEL_REQUESTED event with the same seq in 6 run states (B-05). | PASS |
| RepeatContract | test_cancel_by_other_actor_already_recorded_in_each_state | Refuse a cancel by another actor in 6 run states (B-05). | PASS |
| RepeatContract | test_cancel_after_needs_review_cancel_keeps_run_in_review | Keep NEEDS_REVIEW after a repeat of an earlier cancel (B-05). | PASS |
| RepeatContract | test_review_seq_repeat_of_old_review_returns_its_event | Return the REVIEW_RESOLVED event of review 1. Keep review 2 open (m-39). | PASS |
| RepeatContract | test_review_seq_unknown_not_found_and_different_call_already_recorded | Give NOT_FOUND for an unknown seq. Give ALREADY_RECORDED for a different call (m-39). | PASS |
| RepeatContract | test_end_exact_repeat_returns_ended_event | Return the stored ENDED event for an equal end. Refuse another end. | PASS |
| PayloadRuleContract | test_write_names_missing_payload_not_found | Give NOT_FOUND in 5 writes that name an absent payload. | PASS |
| PayloadRuleContract | test_write_names_purged_payload_refused | Give PAYLOAD_PURGED for a purged payload. Permit a new put. | PASS |
| PayloadRuleContract | test_checkpoint_after_purge_of_shared_payload | Keep or refuse a shared state payload after a purge. Permit a new put. | PASS |
| CodeRuleContract | test_end_failed_without_code_refused | Refuse FAILED or LOST with no code. Refuse an unknown code. | PASS |
| CodeRuleContract | test_mark_review_without_effect_not_found | Refuse a review mark for a key with no effect. | PASS |
| ArgumentContract | test_refused_write_changes_nothing | Leave run, effects and events equal after 14 refused writes. A float 1.5 for `reserve_micro_usd` or `charge_micro_usd` gives BAD_ARGUMENT (ruling 5e). | PASS |
| ArgumentContract | test_refused_claim_and_resolve_change_nothing | Leave state equal after a bad worker, a bad lease or a bad actor (M-16). | PASS |
| ArgumentContract | test_refused_resolve_review_actor_changes_nothing | Refuse a lone surrogate actor in resolve_review (M-16). | PASS |
| ArgumentContract | test_bad_claim_does_not_block_sweep_or_later_claim | Keep sweep and claim working for 2 tenants after a bad claim (M-16). | PASS |
| ArgumentContract | test_lease_seconds_bounds_for_claim_and_heartbeat | Refuse lease 0, 86,401 and True. Accept 1 and 86,400 (M-16). | PASS |
| ArgumentContract | test_enum_argument_accepts_text_value | Accept enum text. Refuse BANANA with BAD_ARGUMENT. | PASS |
| ArgumentContract | test_run_created_body_keys | Give the exact 10 keys of RUN_CREATED. | PASS |
| ArgumentContract | test_wrong_tenant_same_as_missing_run | Give one code and one detail for a wrong tenant and a missing run, 17 methods. | PASS |
| ArgumentContract | test_returned_event_is_a_copy | Keep the chain valid after a change of a returned event. | PASS |
| TypeContract | test_wrong_type_argument_gives_bad_argument_not_raw_error | Give BAD_ARGUMENT, no raw Python error, no bad value in the detail, for 731 calls (m-38). A float for an `int` argument gives BAD_ARGUMENT only. BAD_DIGEST is for text only. | PASS |
| NulContract | test_nul_in_text_argument_gives_bad_argument_and_no_change | Refuse the text "W X" in each text, digest and enum argument of each method with BAD_ARGUMENT. State stays equal. The detail holds no value (M-18). | PASS |
| NulContract | test_nul_in_code_revisions_gives_bad_argument_and_no_change | Refuse NUL in a `code_revisions` item with BAD_ARGUMENT (M-18). | PASS |
| NulContract | test_nul_in_mapping_key_or_value_gives_bad_argument_and_no_change | Refuse NUL in a pins key or value, a usage key, and a note or engine body key or value, nested too (M-18). | PASS |
| NulContract | test_payload_bytes_with_nul_stay_valid | Accept payload bytes that hold a NUL byte. Bytes are not text (M-18). | PASS |
| DigestRuleContract | test_resolve_review_without_evidence_digest_is_accepted | Accept `evidence_digest` None. The body holds None. An equal repeat returns the same event (ruling 5a). | PASS |
| DigestRuleContract | test_bad_digest_detail_names_argument_not_value | Give BAD_DIGEST with the detail `effect_key` for the raw key "abc" (m-49). | PASS |
| DigestRuleContract | test_resolve_review_evidence_digest_text_and_non_text | Give BAD_DIGEST for text "abc". Give BAD_ARGUMENT for 7 and for bytes. Accept a good digest (ruling 5c). | PASS |
| DigestRuleContract | test_cancel_sets_flag_on_running_run_and_sweep_ends_it | Set `cancel_requested` on a RUNNING run. The sweep ends it as CANCELLED. | PASS |
| DigestRuleContract | test_cancel_flag_survives_review_continue_and_next_claim | Keep the flag after CONTINUE. The next claim gives RECOVERING with the flag. | PASS |
| DepthContract | test_body_depth_1_to_64_accepted_65_and_66_refused | Accept body levels 1 to 64 and refuse 65 and 66 with BAD_ARGUMENT in the note and 3 engine kinds (M-19, plan 2.17 item 7). | PASS |
| DepthContract | test_same_last_accepted_depth_in_every_method | Find the last accepted depth 64 in each method (m-57, plan 2.17 item 9). | PASS |
| DepthContract | test_refused_deep_body_changes_nothing_and_retry_gives_same_code | Keep run row, events, effects and purge count equal after a refusal. A retry gives BAD_ARGUMENT, never ILLEGAL_TRANSITION (M-19). | PASS |
| DepthContract | test_refused_deep_dict_subclass_changes_nothing | Refuse a dict subclass of 65 levels with no change. Accept 64 levels (M-19, probe T1). | PASS |
| DepthContract | test_resumed_with_64_levels_passes_and_65_keeps_recovering | RESUMED with 64 levels gives RUNNING. With 65 levels the run stays RECOVERING and adds no event (M-19). | PASS |
| PayloadDigestContract | test_get_payload_bad_digest_text_names_argument_not_value | Give BAD_DIGEST with the detail `digest` for "abc", 64 upper case characters and 65 hex characters (m-55). | PASS |
| PayloadDigestContract | test_get_payload_valid_unknown_digest_gives_not_found | Give NOT_FOUND for a valid digest with no payload (m-55). | PASS |
| PayloadDigestContract | test_get_payload_non_text_digest_gives_bad_argument | Give BAD_ARGUMENT for a digest that is not text (m-55). | PASS |
| TestPortSignatures | test_port_signatures_keyword_only | Match each port and memory method to plan 2.2 (port and memory store). | PASS |
| TestPortSignatures | test_port_has_all_methods_with_read_effects | List 23 methods with read_effects (port and memory store). | PASS |
| TestPortSignatures | test_port_defaults | Keep the defaults lease 30, after_seq 0, max_resumes 3 (port and memory store). | PASS |
| TestModel | test_error_codes_match_plan_list | Use the plan error code names. | PASS |
| TestModel | test_digest_with_trailing_newline_refused | Refuse a final newline. | PASS |
| TestRegistry | test_registry_refuses_duplicate_scheme | Refuse a second adapter for a scheme. | PASS |

## Test hooks (OI-13)

The class `TamperMemoryStore` in `tests/memory_harness.py` changes a body, changes `v` and removes the last event.
The harness protocol has the hooks `tamper_event`, `tamper_version` and `drop_last_event`.
The hook `reset` empties the store. The hook `raw_call` calls one store method with raw arguments and returns the code and detail, or a RAW code for a Python error.

## Harness reads (rev-003 M-14)

The harness reads effects with `read_effects`. It reads no private field of the store.
Only the subclass `TamperMemoryStore` reads `_purge_audit`. The purge checks use the PAYLOAD_PURGED events and the `get_payload` codes.

## Type matrix (m-58)

The type matrix has no exception. Each bad value, a lone surrogate and U+0000 included, gives BAD_ARGUMENT.
A digest argument with bad hex text is not in the matrix. The case `test_resolve_review_evidence_digest_text_and_non_text` covers it.

## Open points

The first cancel on a NEEDS_REVIEW run ends it. A repeat of a cancel that came before the review leaves the run in NEEDS_REVIEW. The orchestrator can confirm this reading of plan 2.17 item 6.

## Cases that wait

1. Engine case: the engine checks `cancel_requested` after each claim and before each intent (rev-005 section 4). The engine module is not in this branch. The case waits for I2. The store side runs now in the two cancel flag cases.
2. Optional `str` subclass row (m-47): not written. It is not a tag blocker.
