# Module: adapters.deepagents

Status: phase 2. The adapter wraps a Deep Agents agent. The agent is a compiled LangGraph graph. The module imports `langchain_core` only inside the state helpers. The extra `deepagents` installs the packages for the tests.

## Behavior

1. `effect_tool(session, safety_class, fn, counter=...)` wraps a tool function. The call runs through `Session.effect`. The tool keeps its name, its docstring and its arguments for the model.
2. A tool parameter named `effect_key` is hidden from the model. The adapter passes the effect key at the call.
3. The step of a call is the tool name, 16 hex characters of the digest of the arguments, and a count. The count is the number of equal calls in the current segment. A float in the arguments gives FLOAT_IN_HASHED_BODY.
4. The step does not use the tool call id of the model. After a restore, the model can ask again with a new call id. The same arguments give the same step. The recorded result returns and no tool runs a second time.
5. `StepCounter.reset()` runs after each checkpoint. A checkpoint opens a new segment. The count starts at 0 in the new segment.
6. `run_agent(session, agent, state, counter=...)` streams the agent. It takes no checkpoint at the first value. It takes a checkpoint through the policy after each later value.
7. The checkpoint payload is `{"messages": [...], "todos": [...]}` as plain JSON. A float is stored as text.
8. A restore drops a last AI message with tool calls that have no answer. The model is asked again. A tool that did not run has no receipt. A tool that ran has a receipt and returns its stored result.
9. Files in the virtual file system of the agent are not part of the checkpoint in phase 2.

## Tests

| Class | Function | Goal |
|---|---|---|
| `DeepAgentsKillTests` | `test_kill_after_lot_1_before_the_checkpoint_gives_one_booking_for_each_lot` | A kill after lot-1 gives 2 bookings in total. |
| `DeepAgentsKillTests` | `test_kill_before_lot_2_restores_the_graph_state_and_books_lot_2_once` | A kill after a checkpoint restores the chat and books lot-2 once. |
| module | `test_step_counter_counts_per_key_and_resets` | The counter counts per key and resets. |
| module | `test_tool_hides_effect_key_and_books_the_same_call_once` | The model sees no `effect_key`. A repeat after a reset books once. |
| module | `test_two_equal_calls_in_one_segment_get_two_steps` | Two equal calls in one segment give two bookings. |
| module | `test_plain_state_round_trip_drops_an_unanswered_tool_call` | An unanswered tool call is dropped at restore. |
| module | `test_plain_state_round_trip_keeps_an_answered_tool_call_and_has_no_float` | An answered chat stays whole. A float becomes text. |

Sample walkthroughs.

1. `test_kill_after_lot_1_before_the_checkpoint_gives_one_booking_for_each_lot`. The scripted model asks to book lot-1 and then lot-2. W1 books lot-1 and dies. W2 starts with no checkpoint. The model asks for lot-1 again. The step has a receipt and the broker is not called. W2 books lot-2. The broker holds 2 rows.
2. `test_kill_before_lot_2_restores_the_graph_state_and_books_lot_2_once`. W1 books lot-1, takes a checkpoint and dies before lot-2. W2 restores the chat that holds the answer for lot-1. The model asks for lot-2. The broker holds 2 rows.
3. `test_tool_hides_effect_key_and_books_the_same_call_once`. The tool takes `lot` and `effect_key`. The signature shows `lot`. Book lot-1, reset the counter, book lot-1 again. The broker holds 1 row.
