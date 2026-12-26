# Module: adapters.generic

Status: phase 1. The adapter wraps the engine for a sequential agent. It adds no dependency.

## Behavior

1. `open_session(store, tenant=..., worker=..., code_revisions=[...])` calls `engine.recovery.recover`. It returns a `Session`, or None when no run fits.
2. A run that waits for review, or that the recovery ended, gives None. The lease of that run stops.
3. `Session.effect(safety_class, step=None, reserve_micro_usd=0)` is a decorator. The decorated function runs only through `EffectRunner.run_effect`.
4. The request of an effect is `{"args": [...], "kwargs": {...}}`. It must be JSON. The log holds a decimal number as `{"$float": "23.45"}`. The function and the caller get the number 23.45. NaN, infinity and a dict with the key `$float` give BAD_ARGUMENT.
5. A function with a parameter named `effect_key` receives the effect key. Use it as the idempotency key of the external target.
6. A function returns a dict or an `EffectResult`. Any other value gives BAD_ARGUMENT and an ERROR receipt.
7. A decorated function returns the result dict. A repeat of the same step returns the stored dict and calls nothing.
8. Step keys. An explicit `step` is the best choice. With no step, the engine uses the ordinal counter `n:0`, `n:1`. A call can set `_step="lot-2"`.
9. The ordinal counter is for sequential code only. A call with no step from another thread raises BAD_ARGUMENT (plan 2.4.4 item 3).
10. A step name in a new segment (after a checkpoint) gives a new key. Use one step name for one effect in one segment.
11. `Session.checkpoint(state)` and `checkpoint_if_due(state)` call the checkpointer. `restored_state()` returns the last state, or None.
12. `Session.end(state, code)` ends the run through the lease. `with session:` starts and stops the heartbeat thread.

## Redaction

13. `open_session(..., redactor=...)` sets the redactor. The default is `RuleRedactor()` in redact mode. The request, the result and the checkpoint state pass through it before each write.
14. The live caller gets the redacted result. A result with a token returns `"[REDACTED]"` in place of the token, also on the first call.
15. A `SecretRef` argument goes to the tool as given. The log holds `secretref:NAME`.
16. Refuse mode raises SECRET_FINDING for a request before the intent. A secret in a result gives a receipt with the redacted result. The call then raises SECRET_FINDING. A repeat of the step returns the stored result and calls nothing.
17. Before the first effect of a session, the adapter writes a NOTE with `app_kind` `adapter.redactor`. The body holds the fingerprint of the redactor: SHA-256 of the rule version, the mode, the key names, the exceptions and one scrypt digest for each known value. The digest list is sorted. The note holds no known value.
18. A session that resumes a run with a note of another fingerprint raises BAD_ARGUMENT (detail `redactor`) before any effect. A run with no note is accepted.
19. Residual risk. A person who can read the database can guess a known value offline and confirm it with its scrypt digest. Known values must have high entropy.
20. A refused resume appends one note `adapter.redactor_mismatch` before the error. A refuse-mode finding in a result appends one note `adapter.secret_finding` with the labels and no value.
21. A custom redactor needs a `fingerprint()` method. Without it, the adapter uses the class name. Two settings of one class then give one fingerprint.
22. A run made by an earlier branch build has no redactor note. The adapter accepts it. This case is not supported before the first release.

## Coroutine tools

`async_effect(session, safety_class, step=...)` wraps a coroutine function. It gives the same record as `Session.effect`.

```python
@async_effect(session, EffectClass.EXTERNAL_IDEMPOTENT, step="lot-1")
async def book(lot: str, effect_key: str) -> dict:
    return await broker.book(lot, idempotency_key=effect_key)
```

1. Each call needs a step name. Use `step=` or `_step=`. Calls that run at the same time have no safe order.
2. The tool runs in the event loop of the caller. The store calls run in one more thread for each call, so they do not block the loop.
3. A cancel of the caller goes to the tool. The caller gets `CancelledError` after the tool stops.
4. A cancel before the tool starts sends nothing, and a retry is allowed. A cancel after the tool starts has an unknown result. An unsafe intent stays open.
5. A tool that ignores a cancel holds the caller until the tool ends.
6. `open_session`, `checkpoint` and `end` are normal functions. They block the loop for a short time. A checkpoint raises OPEN_INTENT while an effect runs.
7. Two calls with one step name at the same time: one runs, the other raises OPERATION_CONFLICT.
8. If the loop closes before the tool ends, the thread ends and the intent stays open.

## Tests

| Class | Function | Goal |
|---|---|---|
| module | `test_same_step_twice_runs_the_broker_once` | Return the memo for a repeat of a step. |
| module | `test_effect_key_goes_to_the_function_as_idempotency_key` | Give the effect key to the tool. |
| module | `test_ordinal_steps_give_distinct_keys` | Give distinct keys with no step. |
| module | `test_step_argument_overrides_the_step_of_one_call` | Set the step for one call. |
| module | `test_ordinal_call_from_another_thread_is_refused` | Refuse an ordinal key in a thread. |
| module | `test_result_that_is_not_a_mapping_is_refused` | Refuse a result that is not a dict. |
| module | `test_effect_result_object_carries_the_charge` | Record the charge of a model call. |
| module | `test_second_worker_restores_state_and_skips_recorded_effect` | Skip a recorded booking after a restore. |
| module | `test_end_marks_the_run_succeeded` | End the run through the session. |
| module | `test_open_session_gives_none_when_no_run_fits` | Return None for another code revision. |
| module | `test_checkpoint_if_due_follows_the_policy` | Checkpoint after a booking only. |
| module | `test_second_worker_with_another_redactor_is_refused_and_books_once` | Refuse a resume with another redactor. |
| module | `test_second_worker_with_the_same_redactor_resumes` | Accept a resume with the same redactor. |
| module | `test_refuse_mode_secret_result_keeps_the_receipt_and_calls_once` | Keep the receipt for a secret result. |
| module | `test_secret_ref_argument_is_logged_as_a_handle` | Log a SecretRef as a handle. |
| module | `test_checkpoint_state_is_redacted` | Redact the checkpoint state. |
| module | `test_redactor_mismatch_leaves_a_note_for_the_operator` | Leave one note for a refused resume. |
| module | `test_secret_result_in_refuse_mode_leaves_a_finding_note` | Leave a finding note with no value. |

Sample walkthroughs.

1. `test_same_step_twice_runs_the_broker_once`. Book lot-1 of 100 shares with step `lot-1` two times. The ledger has 1 row. Both results are equal.
2. `test_effect_key_goes_to_the_function_as_idempotency_key`. Book lot-1. The ledger key equals the effect key in the log. It has 64 hex digits.
3. `test_ordinal_steps_give_distinct_keys`. Book lot-1 and lot-2 with no step. The log has 2 effect keys. The ledger has 2 rows.
4. `test_step_argument_overrides_the_step_of_one_call`. Call with `_step="lot-2"`. The ledger key equals the key of step `lot-2`.
5. `test_ordinal_call_from_another_thread_is_refused`. A thread books lot-1 with no step. The call raises BAD_ARGUMENT. The ledger stays empty.
6. `test_result_that_is_not_a_mapping_is_refused`. A read returns the number 5. The call raises BAD_ARGUMENT.
7. `test_effect_result_object_carries_the_charge`. A scripted model call returns a reply and a charge of 20,000. The run shows 20,000 charged.
8. `test_second_worker_restores_state_and_skips_recorded_effect`. W1 checkpoints turn 0, books lot-1 and dies. W2 restores turn 0 and runs lot-1. The ledger has 1 row.
9. `test_end_marks_the_run_succeeded`. End R-TRADE-0042. The run is SUCCEEDED.
10. `test_open_session_gives_none_when_no_run_fits`. A worker of rev-b2 asks for a run of rev-a1. It gets None.
11. `test_checkpoint_if_due_follows_the_policy`. After one read no checkpoint is due. After a booking the checkpoint is taken.
12. `test_second_worker_with_another_redactor_is_refused_and_books_once`. W1 books lot-1 and dies. W2 has one known value more. W2 raises BAD_ARGUMENT. The ledger has 1 row.
13. `test_second_worker_with_the_same_redactor_resumes`. W1 and W2 use the default redactor. W2 repeats lot-1. The ledger has 1 row.
14. `test_refuse_mode_secret_result_keeps_the_receipt_and_calls_once`. A tool returns a token. The call raises SECRET_FINDING. A second call returns the stored result. The tool ran once.
15. `test_secret_ref_argument_is_logged_as_a_handle`. Pass `SecretRef("broker-key")`. The tool gets the ref. The log holds `secretref:broker-key`.
16. `test_checkpoint_state_is_redacted`. Checkpoint a state with a raw key. No stored payload holds the key.
17. `test_redactor_mismatch_leaves_a_note_for_the_operator`. W2 has another known value and fails two times. The log holds one `adapter.redactor_mismatch` note.
18. `test_secret_result_in_refuse_mode_leaves_a_finding_note`. A tool returns a token in refuse mode. The call raises. The log holds a finding note with the labels and no token.

## Tests for coroutine tools, decimal numbers and parallel steps

| Class | Function | Goal |
|---|---|---|
| TestAsyncEffect | `test_result_is_recorded_and_reused` | Result is recorded and reused. |
| TestAsyncEffect | `test_gather_runs_steps_at_the_same_time` | Gather runs steps at the same time. |
| TestAsyncEffect | `test_cancel_leaves_an_unsafe_intent_open` | Cancel leaves an unsafe intent open. |
| TestAsyncEffect | `test_cancel_before_the_send_calls_nothing` | Cancel before the send calls nothing. |
| TestAsyncEffect | `test_tool_error_reaches_the_caller` | Tool error reaches the caller. |
| TestAsyncEffect | `test_step_and_coroutine_are_required` | Step and coroutine are required. |
| TestAsyncEffect | `test_context_variables_reach_the_tool` | Context variables reach the tool. |
| TestAsyncEffect | `test_same_step_at_the_same_time_sends_once` | Same step at the same time sends once. |
| TestAsyncEffect | `test_closed_loop_ends_the_thread` | Closed loop ends the thread. |
| TestNumbers | `test_round_trip_keeps_each_number` | Round trip keeps each number. |
| TestNumbers | `test_unsafe_values_are_refused` | Unsafe values are refused. |
| TestNumbers | `test_unsafe_call_with_a_price_is_recorded_once` | Unsafe call with a price is recorded once. |
| TestNumbers | `test_checkpoint_state_keeps_a_price` | Checkpoint state keeps a price. |
| TestNumbers | `test_redacted_digits_come_back_as_text` | Redacted digits come back as text. |
| TestStepGuard | `test_two_threads_send_one_payment` | Two threads send one payment. |
| TestStepGuard | `test_checkpoint_is_refused_while_a_step_runs` | Checkpoint is refused while a step runs. |
| TestStepGuard | `test_step_waits_for_a_checkpoint` | Step waits for a checkpoint. |

1. `test_result_is_recorded_and_reused`. Await book("lot-1") twice. The broker gets 1 call with a 64 character key.
2. `test_gather_runs_steps_at_the_same_time`. Start 40 lots. Each waits for the other 39. All 40 finish.
3. `test_cancel_leaves_an_unsafe_intent_open`. Send lot-1 and cancel. The cleanup ends first. The intent is open. No resend.
4. `test_cancel_before_the_send_calls_nothing`. Cancel at the first await. The broker gets 0 calls. A repeat books lot-1 once.
5. `test_tool_error_reaches_the_caller`. The broker raises ValueError. The caller gets ValueError. The receipt is ERROR.
6. `test_step_and_coroutine_are_required`. Give no step. Get BAD_ARGUMENT and no intent. Decorate a plain function. Same.
7. `test_context_variables_reach_the_tool`. Set trader U-ANA. The coroutine reads U-ANA.
8. `test_same_step_at_the_same_time_sends_once`. Gather two payments with step "pay". The bank gets 1 call. One is refused.
9. `test_closed_loop_ends_the_thread`. Close the loop during a payment. The thread ends. The intent stays open.
10. `test_round_trip_keeps_each_number`. Encode 23.45, 1.0, -0.0 and 1e-07. Decode. Get the same types and text.
11. `test_unsafe_values_are_refused`. Encode NaN. Get BAD_ARGUMENT. Encode a dict with "$float". Get it too.
12. `test_unsafe_call_with_a_price_is_recorded_once`. Refund 54.04. The result holds 54.04. A repeat returns it and sends no call.
13. `test_checkpoint_state_keeps_a_price`. Checkpoint a total of 99.9. Release the run. W2 restores a total of 99.9.
14. `test_redacted_digits_come_back_as_text`. The known value is 778899. A tool returns 778899.5. Get "[REDACTED].5" two times.
15. `test_two_threads_send_one_payment`. Two threads pay 54.04 with step "pay". The bank gets 1 call. One thread fails.
16. `test_checkpoint_is_refused_while_a_step_runs`. Pay runs. Checkpoint raises OPEN_INTENT. Pay ends. Pay again. The bank has 1 call.
17. `test_step_waits_for_a_checkpoint`. A checkpoint runs. Another thread starts "pay". It enters after the checkpoint.
