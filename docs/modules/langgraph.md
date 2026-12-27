# Module: adapters.langgraph

Status: phase 2. The adapter wraps a LangGraph graph. The code does not import LangGraph. A graph is any object with `stream(state, stream_mode="values")`. The extra `langgraph` installs the package for the tests.

## Behavior

1. `effect_node(session, safety_class=..., tool=..., step_of=..., kwargs_of=..., update_of=...)` returns a graph node. The node calls the tool through `Session.effect` with the step that `step_of(state)` gives.
2. The step must be a non-empty text. An empty step gives BAD_ARGUMENT.
3. `run_graph(session, graph, state)` streams the graph. It takes a checkpoint through the checkpoint policy after each value except the first. The graph state is the checkpoint payload.
4. A session with a restored state starts the graph from that state. The state decides where work continues. A step that has a receipt returns the stored result and calls no tool.
5. The first value of the stream is the input state. The adapter takes no checkpoint there. A checkpoint opens a new segment and changes the effect keys. A checkpoint before a repeat would book the same lot a second time.
6. The state must be JSON. A decimal number is permitted. The redactor cleans the state before each checkpoint.
7. A node must derive its step from the state (for example the lot name), never from a counter in memory.

## Async graphs

`async_effect_node` and `arun_graph` are the async forms. The tool is a coroutine function. The graph is any object with `astream(state, stream_mode="values")`.

1. Nodes of one graph step can run at the same time. Each node needs its own step name.
2. `arun_graph` takes a checkpoint after all nodes of one graph step end. The store work runs in a thread, so it does not block the loop.
3. A cancel during a checkpoint waits until the checkpoint ends.
4. With parallel nodes, `step_of` must not use a value that another node of the same graph step changes.

## Tests

| Class | Function | Goal |
|---|---|---|
| `LangGraphKillTests` | `test_kill_after_lot_1_before_the_checkpoint_gives_one_booking_for_each_lot` | A kill after lot-1 and before a checkpoint gives 2 bookings in total. |
| `LangGraphKillTests` | `test_kill_before_lot_2_restores_the_graph_state_and_books_lot_2_once` | A kill after a checkpoint restores `next=1` and books lot-2 only. |
| module | `test_effect_node_refuses_an_empty_step` | An empty step gives BAD_ARGUMENT before any call. |
| module | `test_effect_node_returns_the_update_for_the_state` | The node returns the update of the tool result. |

Sample walkthroughs.

1. `test_kill_after_lot_1_before_the_checkpoint_gives_one_booking_for_each_lot`. W1 books lot-1 of 100 shares and dies. W2 starts with no checkpoint, repeats the step `lot-1` and calls no broker. W2 books lot-2. The broker holds 2 rows.
2. `test_kill_before_lot_2_restores_the_graph_state_and_books_lot_2_once`. W1 books lot-1 and takes a checkpoint with `next=1`. W1 dies before lot-2. W2 restores the state, books lot-2 and ends. The broker holds 2 rows.
3. `test_effect_node_refuses_an_empty_step`. The step function returns "". The node raises BAD_ARGUMENT. The broker holds 0 rows.
4. `test_effect_node_returns_the_update_for_the_state`. State `next=0`, lot-1. The update holds `next=1` and the booking of lot-1.

## Tests for async graphs

| Class | Function | Goal |
|---|---|---|
| TestAsyncLangGraph | `test_parallel_nodes_overlap_and_a_checkpoint_follows` | Parallel nodes overlap and a checkpoint follows. |
| TestAsyncLangGraph | `test_second_worker_repeats_no_booking` | Second worker repeats no booking. |
| TestAsyncLangGraph | `test_cancel_lets_the_checkpoint_end` | Cancel lets the checkpoint end. |
| TestAsyncLangGraph | `test_empty_step_is_refused` | Empty step is refused. |

1. `test_parallel_nodes_overlap_and_a_checkpoint_follows`. Lot-1 waits for the start of lot-2. Both end. The log has 2 checkpoints.
2. `test_second_worker_repeats_no_booking`. W1 books lot-1, takes a checkpoint and stops before lot-2. W2 starts at next=1.
3. `test_cancel_lets_the_checkpoint_end`. Cancel the graph while a checkpoint runs. The checkpoint is in the log.
4. `test_empty_step_is_refused`. The step function gives "". Raise BAD_ARGUMENT. The broker gets no call.
