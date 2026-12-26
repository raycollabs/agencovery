# Agencovery

Agencovery is a Python library for recovering AI agent runs after a worker crashes. It records an intent before each effect and a receipt after it. A replacement worker can use that history to decide what to replay, what to check, and when to ask for review.

## Try a crash and recovery

Use Python 3.11 to 3.13. Install the library in your virtual environment.

```bash
python -m pip install agencovery
```

Run the [trade booking demo](docs/demo.md).

```bash
agencovery demo
```

The first worker stops after the demo broker books the first lot but before the worker saves the receipt. The replacement worker retries with the same idempotency key. The broker recognizes that key and returns the original booking. Look for **2 bookings** in the ledger after both lots finish.

## Examples and integrations

| Start here | What to look for |
| --- | --- |
| [Batch jobs](examples/batch_jobs/) | Five of ten workers stop at different points. The [recorded run](examples/batch_jobs/PROOF.txt) finishes all ten jobs with 100 ledger entries and no duplicates. |
| [Trade flows](examples/trade_flows/) | Follow 40 trades through a simulated Kafka topic and a transactional outbox. The [side-by-side run](examples/trade_flows/PROOF.txt) shows zero duplicate bookings with Agencovery and four with a naive retry. |
| [LangGraph adapter](docs/modules/langgraph.md) | See how the adapter wraps a graph and inspect the [worker recovery test](tests/kill/test_langgraph_kill.py). |
| [Deep Agents adapter](docs/modules/deepagents.md) | Follow the agent integration and inspect the [worker recovery test](tests/kill/test_deepagents_kill.py). |

## Results on real agent runs

We used 1,980 recorded customer service agent runs. In the 1,502 runs with an accepted write, we simulated a crash after each write: 2,405 crashes. With Agencovery, the target stored **zero duplicate writes**. When the target has no key and no lookup, the run stops for review. When the target obeys keys, LangGraph with a stable key gives the same result. Read the [method and limits](docs/modules/tau-replay.md).

## How an agent platform resumed a DeepSeek session

What happens if a worker stops just after it saves a design? In an agent platform integration test with Agencovery v0.3.0rc9, we simulated that interruption immediately after the `DESIGN` checkpoint. A second worker claimed the run at generation 2 and finished the session.

The session made **two live DeepSeek calls**. The event log contained **zero duplicate stage acceptances**, measured by effect key. The [trade-flow example](examples/trade_flows/PROOF.txt) checks duplicate bookings separately.

## Status

The [source on `main`](https://github.com/raycollabs/agencovery) supports in-memory storage, SQLite and optional PostgreSQL. The API can change before 1.0. See the [version policy](docs/versioning.md), [guarantees](docs/guarantees.md) and [threat model](docs/threat-model.md).

## Checks

Run all repository checks with one command:

```bash
python .github/scripts/run_checks.py
```

The checks are: lint, format, type check, comment lint, secret scan, name scan and tests. The PostgreSQL tests skip when `AGENCOVERY_TEST_PG_DSN` is not set.

## Licence

Apache-2.0. See `LICENSE` and `NOTICE`.
