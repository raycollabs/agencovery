# Benchmark: how to repeat it

This folder holds the reproducible benchmark of Agencovery (plan 8.3).
The benchmark calls no model. It costs USD 0. It needs no network.
The scripted model returns fixed replies. The fake broker is a SQLite file.

## What the benchmark measures

| Measure | Source |
|---|---|
| Recovery rate after a real kill | Kill matrix, polaris checks 1 to 8 |
| Duplicate bookings for each effect class | Kill matrix, polaris checks 2 and 3 |
| Time from kill to RESUMED (p50, p95) | Kill matrix, column `resume_seconds` |
| Extra intents for each kill | Kill matrix, count of intents above 7 |
| Write overhead for each effect (intent, receipt, p50, p95) | `bench/overhead.py` |
| Log bytes for each effect | `bench/overhead.py` |
| Share of wall time in model calls | Scripted delay of 800 ms for each call |

PostgreSQL runs when `AGENCOVERY_TEST_PG_DSN` is set. Without it the result file says `SKIPPED:no AGENCOVERY_TEST_PG_DSN`.
The benchmark publishes no number for other products.

## Inputs

1. Seeds: 0 to 49 for the quick run. 0 to 999 for the full run. A seed repeats the same run.
2. Lease time: 30 s on a frozen file clock. The parent advances the clock by 31 s after each kill.
3. Latency profile of the scripted model: `fixed`, 800 ms for each call (not slept).
4. Stores: memory and SQLite. Each seed has its own store.
5. The JSON files name the commit hash, the Python version, the SQLite version, the system and the CPU count.

## Steps

Run each step from the repository root. Each step is one line.

1. Create the environment: `python -m venv .venv`
2. Install the package: `.venv/Scripts/python -m pip install -e ".[dev]"`
3. Unset each provider key variable. The harness refuses to start when one is set.
4. Run the benchmark: `.venv/Scripts/python -m bench.benchmark --out bench/results`
5. Read `bench/results/benchmark.json`. It holds the summary.
6. Read the raw files: `kill_matrix.csv`, `kill_matrix.json`, `overhead.csv`, `overhead.json`.
7. Run only the kill matrix: `.venv/Scripts/python -m bench.kill_matrix --quick --out bench/results`
8. Run the full kill matrix (1,000 seeds): `.venv/Scripts/python -m bench.kill_matrix --full --out bench/results`
9. Run only the overhead: `.venv/Scripts/python -m bench.overhead --out bench/results`

On Linux, use `.venv/bin/python`. The kill uses SIGKILL there. On Windows, the kill uses `taskkill /F`.

## Repeat rule (plan 8.3 item 5)

A second person runs steps 1 to 4 on a second machine.
The polaris results must be equal: `polaris_failures` is 0 and `recovery_rate` is 1.0.
The medians of the overhead must be within 20%.
The times of `resume_seconds` and the overhead depend on the machine. Compare the medians only.

## Output files

| File | Content |
|---|---|
| `kill_matrix.csv` | One row for each seed: seed, store, fault point, end state, broker count, resume seconds |
| `kill_matrix.json` | Counts, failures, recovery rate, p50 and p95 of the resume time |
| `overhead.csv` | One row for each effect and store: intent and receipt time in microseconds |
| `overhead.json` | p50 and p95, log bytes for each effect, model share, environment |
| `benchmark.json` | All summary values and the inputs in one file |

## Known limits

1. The TIME fault point kills at a random time. The row of that seed can differ between runs.
2. The frozen clock gives no real lease expiry on memory and SQLite. The PostgreSQL store adds the clock offset to the server time, so a lease there also ends after 30 s of real time. The kill harness tests the claim rule, not the wall clock.
3. The fake broker leaks a SQLite connection in its constructor until garbage collection (finding FB-1).
