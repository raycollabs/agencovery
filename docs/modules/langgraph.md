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
