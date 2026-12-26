# Crash replay of real agent runs

`bench/tau_replay.py` reads 1980 recorded agent runs. It replays the 1502 runs that have an accepted write. The runs come from tau-bench (MIT licence, commit `59a200c`). They hold airline and retail customer service work.

```bash
python tools/fetch_tau.py --out ../tau-data
python bench/tau_replay.py --data ../tau-data --out tau.json
```

The script needs the `langgraph` extra. `tools/fetch_tau.py` downloads 52 MB and checks each file. The repository does not hold the data.

## Method

1. Keep each read call and each write call that the shop accepted. A refused write has no effect, so the script drops it.
2. For each write call, start a new run. Crash after the shop accepts the call and before the worker records it. Then resume.
3. Count the extra stored writes, the repeated calls and the writes that did not run.

## Result, 2026-12-26

| Mode | Cases | Finished | Waits for review | Extra stored writes | Repeated calls | Writes not run |
|---|---|---|---|---|---|---|
| LangGraph 1.2.25, target without keys | 2405 | 2405 | 0 | 2405 | 2405 | 0 |
| LangGraph 1.2.25, target with keys | 2405 | 2405 | 0 | 0 | 2405 | 0 |
| Agencovery, target without keys or lookup | 2405 | 0 | 2405 | 0 | 0 | 1315 |
| Agencovery, target with lookup | 2405 | 2405 | 0 | 0 | 0 | 0 |
| Agencovery, target with keys | 2405 | 2405 | 0 | 0 | 2405 | 0 |

"Repeated calls" counts each call that the target got again. A target with keys gets the call again and stores nothing new. "Writes not run" counts the later writes of a run that waits for review.

The raw file is `bench/results/tau_replay.json`.

## Read the result correctly

1. A target that obeys an idempotency key gives a correct result with both tools. With LangGraph, the application makes the key.
2. Agencovery does not finish a run when the target has no key and no lookup. It stops for a person. It does not write again.
3. The crash is an exception in one process with a memory store and a simulated clock. The kill matrix covers real process kills.
4. The target is a list in memory. No shop, no model and no network are in the test.
5. The crash point is always the worst point. The numbers are not a crash rate.
6. The LangGraph graph runs one call in each super-step with `durability="sync"`.

## A gap that this data showed

1690 of the 2762 recorded write answers hold a decimal number, for example a price of 54.04. Release 0.4.0 refused a decimal number in a result. In the first two files, 410 of 488 runs with a write stopped for this reason with no crash. `Session` now records decimal numbers. All 488 runs finish.

## Tests

| Class | Function | Goal |
|---|---|---|
| TestTauReplay | `test_chat_gives_accepted_calls_only` | Drop refused writes. |
| TestTauReplay | `test_crash_modes` | Check the count of each mode. |

1. `test_chat_gives_accepted_calls_only`. The chat reads an order, gets one refusal, cancels the order and sends a certificate. Three calls stay.
2. `test_crash_modes`. Crash after the cancel. LangGraph with no keys cancels two times. Each other mode cancels one time.
