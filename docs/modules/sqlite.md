# Module: store.sqlite

Status: phase 1. The store runs on one host only. Use PostgreSQL for more than one host.

## Behavior

1. `SqliteStore` implements the `RunStore` port. It gives the same results as `store.memory` for the same calls.
2. The store uses the standard `sqlite3` module only. It adds no dependency.
3. The file runs in WAL mode with `synchronous = FULL` and `foreign_keys = ON`. The busy timeout is 30 s.
4. Each public call runs in one `BEGIN IMMEDIATE` transaction. A call that raises rolls back. A refused call changes no state.
5. The store clock is read inside the write transaction. A worker clock never decides a lease.
6. The claim reads the runs and writes the new generation in the same write transaction. The lock of `BEGIN IMMEDIATE` makes the claim a compare-and-set. A second claimer finds the run taken and gets none.
7. The claim path uses no `RETURNING`.
8. The run row holds `row_version`. Each write to the run row checks the version it read. A mismatch raises STORE_UNAVAILABLE.
9. A SQLite error maps to STORE_UNAVAILABLE. The detail holds the class name of the error and no value.
10. The hash chain, the canonical JSON and the digests come from `agencovery.model`. The store does not copy them.
11. Migration `0002` adds triggers. A `BEFORE UPDATE` or `BEFORE DELETE` on `events` or `checkpoints` aborts the statement.
12. A call after `close` raises STORE_UNAVAILABLE with the detail `closed`.

## Design

1. `SqliteStore` extends `MemoryStore`. The validation, the state machine and the repeat rules are the code of `MemoryStore`. The two stores cannot differ in behavior.
2. Four maps replace the memory maps. They read from SQLite inside the open transaction. They are `RunMap`, `RequestMap`, `PayloadMap` and `AuditList` in `maps.py`.
3. A session holds the runs that one call loads. It loads a run with all events, effects and checkpoints.
4. A successful call ends with a write by `write.py`. It writes the changed run row and the changed effect rows. It also writes the new events and the new checkpoints.
5. `claim`, `sweep` and `purge_payloads` load every run that is not ended. This is a known cost for a large store.

## Files

| Part | File |
|---|---|
| Schema | `store/sqlite/migrations/0001_init.sql` |
| Immutability triggers | `store/sqlite/migrations/0002_immutable.sql` |
| Connection and migration | `store/sqlite/migrate.py` |
| Row load | `store/sqlite/rows.py` |
| Row write | `store/sqlite/write.py` |
| Maps | `store/sqlite/maps.py` |
| Store and descriptor | `store/sqlite/store.py` |

## Migration

1. A file name is `NNNN_name.sql`. The number is the schema version.
2. The store keeps the version in `PRAGMA user_version`.
3. Opening a file applies the missing migrations in one `BEGIN IMMEDIATE` transaction.
4. A file with a higher version than the code gives SCHEMA_VERSION_UNKNOWN.

## Registration

The module exports `DESCRIPTOR` for the scheme `sqlite`. The descriptor name is `store.sqlite`. The URL form is `sqlite:///<path>`. The entry point key in `pyproject.toml` is an orch file (request `i3-002`).

## Limits

1. One host. Do not put the file on a network file system.
2. One writer at a time. Writers wait up to 30 s.
3. A run with a very long log loads in full on each call. The size limits of v0.1 bound this.

## Table names and clock

1. The table names are `runs`, `events`, `effects`, `checkpoints`, `payloads` and `purge_audit`. They differ from the singular names of plan 2.4.1.
2. The schema version is `PRAGMA user_version`. The store has no `schema_version` table.
3. The store clock is the Python host clock. The store reads it inside the write transaction.

## Tests

| Class | Function | Goal |
|---|---|---|
| none | `test_open_sets_wal_mode_and_schema_version` | A new file has WAL mode and the latest schema version. |
| none | `test_future_schema_version_is_refused` | A newer file gives SCHEMA_VERSION_UNKNOWN. |
| none | `test_reopen_keeps_run_state_and_chain` | A reopened file keeps the state and a valid chain. |
| none | `test_failed_flush_rolls_back_the_whole_call` | A failed write rolls back the whole call. |
| none | `test_clock_is_read_inside_the_write_transaction` | The clock runs while the write lock is held. |
| none | `test_registry_opens_sqlite_url` | The registry opens a `sqlite:///` URL. |
| none | `test_two_connections_claim_one_run_with_one_winner` | Two stores claim one run. One gets generation 1. |
| none | `test_events_refuse_update_and_delete` | A raw UPDATE or DELETE on `events` aborts. |
| none | `test_checkpoints_refuse_update_and_delete` | A raw UPDATE or DELETE on `checkpoints` aborts. |
| none | `test_call_after_close_gives_store_unavailable` | A call on a closed store gives STORE_UNAVAILABLE. |
| contract suite | `tests/test_contract_sqlite.py` | The store passes the same contract tests as `store.memory`. |

### Sample walkthroughs

1. `test_open_sets_wal_mode_and_schema_version`: Open a new file. Read `journal_mode` "wal". Read `user_version` 2.
2. `test_future_schema_version_is_refused`: Set `user_version` 99 in the file. Open the store. Get SCHEMA_VERSION_UNKNOWN.
3. `test_reopen_keeps_run_state_and_chain`: Create and claim R-TRADE-0042. Close the store. Reopen it. Read RUNNING and verify the chain.
4. `test_failed_flush_rolls_back_the_whole_call`: Fail the write of a claim. Get STORE_UNAVAILABLE. Claim again. Get generation 1.
5. `test_clock_is_read_inside_the_write_transaction`: Claim R-TRADE-0042. The clock function runs while `BEGIN IMMEDIATE` is open.
6. `test_registry_opens_sqlite_url`: Register `store.sqlite`. Open `sqlite:///<folder>/agc.db`. Create a run. Read it.
7. `test_two_connections_claim_one_run_with_one_winner`: Two stores claim run N of 200 at once. One gets generation 1. The other gets none.
8. `test_events_refuse_update_and_delete`: Make R-TRADE-0042 with event 1. Run `DELETE FROM events WHERE seq = 1`. Get an abort. Count 1 event.
9. `test_checkpoints_refuse_update_and_delete`: Add checkpoint row 1 to R-TRADE-0042. Run a raw UPDATE. Get an abort. Count 1 row.
10. `test_call_after_close_gives_store_unavailable`: Close the store. Call `get_run` for R-TRADE-0042. Get STORE_UNAVAILABLE and no `sqlite3` error.
