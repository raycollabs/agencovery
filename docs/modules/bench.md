# Module: bench parts

These parts do not call the engine. They live in `bench/`.

## Fake broker

`FakeBroker` uses one SQLite file. `book` records a booking with an idempotency key, a lot, a share count and a tenant. `keys_supported` turns key support on or off.

With keys on, a second `book` with the same key returns the first booking id and adds no row. With keys off, each `book` adds a row.

`probe(key)` returns the booking or None. Two processes share the file. Each write uses `BEGIN IMMEDIATE`.

`book_in_child` is the function a spawned process calls.

## Scripted model

`ScriptedModel` takes a reply list, a seed and a latency profile. The profile is `fixed` or `seeded`. The delay unit is milliseconds. The same seed returns the same replies and the same delays. The module does not import a network library. `run` returns the delays. It does not sleep.

## Report

`write_csv` writes the columns seed, store, fault_point, end_state, broker_count, resume_seconds.

`write_summary` writes JSON. It has a count for each end state, `p50`, `p95` and the commit hash from the caller.

`percentile` sorts the times. For one value it returns that value. For more values, rank is `(count - 1) * (pct / 100)`. The result is a linear step between the two nearest times.

Sample: times 1, 2, 3, 4. `p50` is 2.5. `p95` is 3.85.

`refuse_if_provider_key(env)` raises when a name ends with `_API_KEY` or starts with `OPENAI_`, `ANTHROPIC_` or `DEEPSEEK_` and the value is not empty. The error text does not contain the value.
