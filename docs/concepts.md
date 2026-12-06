# Concepts

These meanings come from the v0.1 plan, section 2.1. They describe the design. The code at tag `agc-contract-v0` holds the model, the ports and the memory store. It does not hold the engine.

| Term | Meaning |
|---|---|
| Run | One execution of one agent task. It has a run ID, a tenant and a spec. |
| Generation | An integer. Each claim adds 1. Each write carries it. |
| Lease | `lease_until` in store time. A heartbeat moves it forward. |
| Effect | One call to the outside: a model call, a tool call, or an external write. |
| Safety class | The rule for an effect after a crash. |
| Effect key | The stable identity of one logical effect. |
| Attempt | One execution of an effect key. One key can have many attempts. |
| Intent | The record that the store writes before an attempt. |
| Receipt | The record that the store writes after an attempt. |
| Checkpoint | A safe point. It has the agent state, the workspace snapshot digest, the pins and the segment root. |
| Segment | The events after one checkpoint and before the next. |
| Open segment | The segment after the last checkpoint. |
| Pins | The prompt digest, the rule revision, the model route and the code revision of the run. |
| Fold | A pure function from events to a run view. |

## How the words fit

A worker claims a run. The claim adds 1 to the generation and sets the lease. The store refuses a write that carries an old generation.

The engine writes an intent before the effect. It writes a receipt after the effect. One effect key has one accepted receipt. The effect itself can run more than once. See `docs/guarantees.md`.

A checkpoint closes a segment. The open segment is the part after the last checkpoint. Recovery replays that open segment. It does not replay the closed history as workflow code.

The fold reads events. It does not call the model and it does not call a tool.

## Where the code shows each term

| Term | Code |
|---|---|
| Run state | `model.states:RunState` |
| Effect safety class | `model.types:EffectClass` |
| Effect state | `model.types:EffectState` |
| Reserve | `model.types:Reservation` |
| Event kind | `model.events:EventKind` |
| Claim, generation and lease | `model.types:Claim` |
| Effect record (intent and receipt) | `model.types:EffectRecord` |
| Checkpoint row | `model.types:CheckpointRecord` |
| Run view (the fold output) | `model.types:RunView` |
| Error codes | `model.errors:ErrorCode` |
| Store port | `ports.run_store:RunStore` |
| Memory store | `store.memory:MemoryStore` |

Budget: a receipt that charges more than its reserve sets `over_reserve` to true in the receipt body. Test: `test_receipt_charge_above_reserve_flagged`.

## Planned (not in the code)

1. The engine: claim, fold, recover and sweep loops.
2. The recovery worker and the lease heartbeat.
