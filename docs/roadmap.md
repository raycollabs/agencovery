# Roadmap

Status: for release 0.5.0. No dates.

## Done in phase 3 core

Segment compaction (archive and link), lazy invalidation, decision lineage, offline replay, trajectory export, retry taxonomy, A2A effect class (contract v2).

## Done in 0.4.0

Tenant scope on each claim and sweep, payload masking before storage, controlled external dispatch, signed audit checkpoints in a separate database.

## Done in 0.5.0

Coroutine tools, decimal numbers, a demo in the wheel, a crash replay of recorded agent runs.

## Next

1. Compaction slice B: remove archived event rows of ended runs. Not built, because it touches the three stores, the chain check and the append-only guards, and a mistake could lose log data. Design: a store method `prune_compacted(run_id, first_seq, last_seq)` for ended runs only; keep event 1 and the link event; the chain check accepts a gap when a SEGMENT_COMPACTED link holds the digest that the next event needs; a side record lists the pruned ranges; PostgreSQL and SQLite guards allow the delete only inside this method. This needs the contract tag `agc-contract-v3`.
2. RAG over run history, with a declared call budget.
3. Frame protocol for untrusted workers.
4. Hill climb on forks with a pinned evaluator.
