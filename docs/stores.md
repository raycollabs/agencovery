# Stores

This page describes the stores that the code at tag `agc-contract-v0` holds.

## Memory store

The class is `store.memory:MemoryStore`. It implements the port `ports.run_store:RunStore`. It keeps all data in one process. It loses all data when the process ends.

1. A refused call changes no state. Test: `test_refused_write_changes_nothing`.
2. Each call with a run ID takes a tenant. A tenant mismatch gives the same error as a missing run. Test: `test_wrong_tenant_same_as_missing_run`.
3. A write from an old generation gives `STALE_GENERATION`. Test: `test_stale_generation_cannot_append`.
4. A sweep moves an expired run to PENDING with `LEASE_EXPIRED`. At the resume limit the run ends FAILED. Tests: `test_sweep_moves_expired_run_to_pending_with_code`, `test_sweep_ends_expired_run_at_resume_limit_failed`.
5. With recovery off, a run with an expired lease ends LOST with an end code. Test: `test_every_run_ends_in_explicit_state`.
6. The store refuses U+0000 in a text argument with `BAD_ARGUMENT`. Test: `test_nul_in_text_argument_gives_bad_argument_and_no_change`.

## Planned (not in the code)

1. PostgreSQL 15 to 17 store. It is the production store. The optional extra `postgres` adds `psycopg`.
2. SQLite store. It is for one machine and for tests.
3. Both stores must pass the same contract suite as the memory store.
