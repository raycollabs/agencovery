# Roadmap

Status: after release candidate 0.3.0rc1. No dates.

## Done in phase 3 core

Segment compaction (archive and link), lazy invalidation, decision lineage, offline replay, trajectory export, retry taxonomy.

## Next

1. Compaction slice B: move archived event rows out of the live table. This changes the `RunStore` port and needs the contract tag `agc-contract-v2`.
2. A2A effect class. This adds an effect class and needs the contract tag `agc-contract-v2`.
3. RAG over run history, with a declared call budget.
4. Frame protocol for untrusted workers.
5. Hill climb on forks with a pinned evaluator.
6. Evidence for launch: 7 nights of the kill matrix with zero failures, an independent review and the launch approval of the user.
