# Guarantees

These sentences are the v0.1 contract. They come from the v0.1 plan, section 1.3. They are not test results. The tests of the engine, the stores and the kill matrix check them, and the results are in `bench/results`. A passing test is not a release approval.

Check date: 2026-12-05.

## What the contract says

1. Each run has at most one writer at a time. The store refuses a write from an old generation.
2. An effect starts only after its intent is in the store ("no intent, no effect").
3. Each effect key has at most one accepted receipt.
4. An effect can run more than once (at-least-once). Agencovery records one result for each key.
5. A target that obeys the idempotency key sees one external effect for each key.
6. After a crash, each run ends in an explicit end state or waits in an explicit wait state with a code. No run stays in RUNNING with an expired lease after a sweep.
7. A restore uses a snapshot only when its digests match the checkpoint.
8. The budget cap counts each unknown model attempt at its reserved maximum.
9. Agencovery does not give: exactly-once external effects without key support, recovery inside one effect, protection against a worker that ignores the fence after the effect started, or high availability of the store.

## How to read them

Sentence 4 and sentence 5 are different. Sentence 4 says the library can run an effect again. Sentence 5 needs the target to obey the key.

Sentence 9 is part of the contract. A page that drops it is wrong.

The reviewer must run checks against the code before a release. A score without those checks does not count. The v0.1 plan, section 8.6, says the user reads this page before launch.
