# Module: store.postgres

Status: wave 1. The code implements the frozen `RunStore` port. The behavior equals `store.memory`.

## Schema

1. Migrations are numbered SQL files in `src/agencovery/store/postgres/migrations/`. The runner applies them in order.
2. The runner takes an advisory lock, so two processes never apply one migration twice.
3. The table `agc_migrations` holds the version, the name and the SHA-256 of each applied file. A changed file gives SCHEMA_VERSION_UNKNOWN.
4. A database with a newer version than the code gives SCHEMA_VERSION_UNKNOWN. The runner refuses a database that is not UTF8.
5. Migrations contain no role name and no private name.

| Table | Content |
|---|---|
| `agc_runs` | One row for each run. The mutable columns are state, lease, counters, codes and totals. |
| `agc_events` | The hash chain. The column `body_text` holds the canonical JSON text of the body. |
| `agc_effects` | The effect projection. One row for each (run, key, attempt). |
| `agc_checkpoints` | One row for each CHECKPOINT event. |
| `agc_payloads` | The bytes for each (tenant, digest). A purge sets `data` to NULL. |
| `agc_purge_audit` | One row for each purged digest. |

## Guards in the database

1. A trigger refuses UPDATE, DELETE and TRUNCATE on events, checkpoints and the purge audit. The SQLSTATE is `AGC01`.
2. A trigger refuses an event that does not extend the chain (seq plus 1, `prev_digest` equals the last digest).
3. A trigger refuses a change of the immutable columns of a run, a counter that moves back and a transition that the model does not permit.
4. An ended run keeps all columns except the totals and `last_seq`.
5. A trigger refuses a change of an effect row that is not in state INTENT. It refuses a change of the key columns.
6. A trigger checks that the bytes of a payload match the digest. It permits only a purge (bytes to NULL) and a new put after a purge.

## Driver and construction

1. `psycopg` 3 is an optional extra named `postgres`. The package keeps `dependencies = []`.
2. The code imports the driver when the store is built. A missing driver gives STORE_UNAVAILABLE with the text `install agencovery[postgres]`.
3. `PostgresStore(dsn, *, clock_shift=None, migrate=True, pool_size=8, schema=None, connect_timeout=5, statement_timeout=30)` opens a small connection pool and applies the migrations.
4. `schema` sets `search_path` of each connection. The default is `agencovery`. The migration makes the schema with `CREATE SCHEMA IF NOT EXISTS`. The tables and `agc_migrations` live in it. The name must match `[a-z_][a-z0-9_]{0,62}`. Else the code is BAD_ARGUMENT.
5. The module exports `DESCRIPTOR` for the schemes `postgres` and `postgresql`. The descriptor name is `store.postgres`.
6. A database error gives STORE_UNAVAILABLE. The detail holds the error class name. It never holds the DSN, a password or a value.
7. `connect_timeout` (seconds, default 5) limits one connect. A server that does not answer gives STORE_UNAVAILABLE in less than 10 s.
8. `statement_timeout` (seconds, default 30) limits one statement. A longer statement gives STORE_UNAVAILABLE with the detail `QueryCanceled`.
9. A call after `close()` gives STORE_UNAVAILABLE with the detail `closed`.
10. The pool is not safe after `fork`. Open a new store in the child process. The pool keeps the process ID. A call from another process ID gives STORE_UNAVAILABLE.

## Transactions and locks

1. Each public method is one transaction. A raise rolls back all writes of the call. A refused call changes no state.
2. Each method checks all arguments and builds the event, the digest and the depth check before the first write.
3. A write method locks the run row with `SELECT ... FOR UPDATE` on (run ID, tenant). One writer appends to one run at a time.
4. A wrong tenant finds no row. The code is RUN_NOT_FOUND with the run ID only.
5. `claim` and `sweep` use `FOR UPDATE SKIP LOCKED`. Two workers never take the same run.
6. A write that names a payload digest locks the payload row with `FOR SHARE`. `purge_payloads` locks the candidate rows with `FOR UPDATE`, then reads the live references.
7. The store retries a call up to 3 times after a deadlock (SQLSTATE 40P01) or a serialization failure (40001). Source: https://www.postgresql.org/docs/current/errcodes-appendix.html
8. The lock timeout is 20 s. A longer wait gives STORE_UNAVAILABLE.

## Clock

1. The store clock is `clock_timestamp()` of the database. The store reads it once in each transaction, before the first use.
2. The lease end, the event time and the sweep use this value. A worker time never decides a lease.
3. The optional `clock_shift` function returns seconds. The store adds them to the database time. Tests use it to move time. Production code leaves it empty.

## Checks that the database holds

1. `CHECK` constraints hold these rules: the state lists, the event kind list, the digest format `^[a-f0-9]{64}$` for all digest columns, a generation of 0 or more, counters of 0 or more, and the lease and owner pairing.
2. The generation of an event is 0 or more, not above 0, because the event RUN_CREATED has generation 0.
3. The database does not enforce these checks of plan 2.17 item 1: the size limit of a body, the keys of a body for each kind, the text limits of arguments and the depth limit. The Python code checks them before each write.
4. A role that turns off triggers can still write a body that is not JSON. `verify_chain` then gives CHAIN_BROKEN. `read_events` gives BAD_DIGEST with the sequence number.

## Hash chain and canonical text

1. The store reuses `event_digest` and `canonical_json` of the frozen model. It does not compute a digest in SQL.
2. The column `body_text` holds the canonical JSON text. The store does not use `jsonb` for a hashed body, so a digest recomputes byte for byte.
3. The column `at` holds the RFC 3339 text that the digest covers.
4. `pins` of a run is `jsonb`. It is not part of a digest.
5. A text argument with U+0000 or a lone surrogate gives BAD_ARGUMENT before any SQL. PostgreSQL text cannot hold U+0000.
6. The database must use the encoding UTF8. The migration runner refuses another encoding.

## Differences from store.memory

| Item | Memory | PostgreSQL | Reason |
|---|---|---|---|
| Clock | Function of the store | `clock_timestamp()` of the database plus `clock_shift` | Many processes share one clock. |
| Event time in one call | New read for each event | One read for each call | Events of one call have one time. |
| `get_run` totals | In memory | A write when the totals flag is set | Lazy cache with a dirty flag. |
| Tamper | Test subclass | Superuser with `session_replication_role = replica` | The guards refuse a normal role. |
| Concurrency | One process lock | Row locks and `SKIP LOCKED` | Many processes. |

## Tests

The tests carry the mark `postgres`. They skip when `AGENCOVERY_TEST_PG_DSN` is not set. They fail when it is set and the server is not reachable. The DSN needs a superuser, because the tamper hooks turn off the triggers for one transaction.

| Class | Function | Goal |
|---|---|---|
| `TestPostgresGuards` | `test_event_update_and_delete_refused` | A raw UPDATE or DELETE on an event aborts. |
| `TestPostgresGuards` | `test_event_outside_the_chain_refused` | An event that does not extend the chain aborts. |
| `TestPostgresGuards` | `test_run_identity_columns_refused` | A change of an immutable run column aborts. |
| `TestPostgresGuards` | `test_transition_table_equals_model` | The SQL transitions equal the model transitions. |
| `TestPostgresGuards` | `test_ended_run_refuses_state_change` | An ended run keeps its state. |
| `TestPostgresGuards` | `test_payload_bytes_checked_against_digest` | Bytes that do not match the digest abort. |
| `TestPostgresMigrations` | `test_second_migrate_applies_nothing` | A second migrate applies 0 files. |
| `TestPostgresMigrations` | `test_changed_migration_refused` | A changed checksum gives SCHEMA_VERSION_UNKNOWN. |
| `TestPostgresMigrations` | `test_newer_database_refused` | A newer version gives SCHEMA_VERSION_UNKNOWN. |
| `TestPostgresStore` | `test_body_text_is_canonical_and_chain_verifies` | The body text is canonical and the chain verifies. |
| `TestPostgresStore` | `test_lease_uses_database_clock` | The lease ends 30 s after the database time. |
| `TestPostgresStore` | `test_parallel_claims_over_two_stores_give_distinct_runs` | Six threads on two stores take six runs. |
| `TestPostgresStore` | `test_wrong_tenant_hides_the_run` | A wrong tenant gives RUN_NOT_FOUND. |
| `TestPostgresStore` | `test_unreachable_database_gives_store_unavailable` | A closed port gives STORE_UNAVAILABLE with no password. |
| `TestPostgresDriver` | `test_missing_driver_gives_clear_error` | No driver gives the install hint. |
| `TestPostgresDriver` | `test_bad_schema_name_refused` | A bad schema name gives BAD_ARGUMENT. |
| `TestPostgresFixRound` | `test_default_schema_makes_no_table_in_public` | The default open puts the tables in `agencovery`. |
| `TestPostgresFixRound` | `test_wrong_port_gives_store_unavailable_in_10_seconds` | A port with no server fails in less than 10 s. |
| `TestPostgresFixRound` | `test_connection_has_the_default_timeouts` | A connection has 30 s statement and 5 s connect timeout. |
| `TestPostgresFixRound` | `test_slow_statement_is_cancelled_by_the_statement_timeout` | A 5 s sleep stops at the 1 s limit. |
| `TestPostgresFixRound` | `test_call_after_close_gives_store_unavailable` | A closed store refuses a call. |
| `TestPostgresFixRound` | `test_event_body_that_is_not_json_gives_clear_codes` | A body that is not JSON gives CHAIN_BROKEN. |
| `TestPostgresFixRound` | `test_changed_process_id_gives_store_unavailable` | A changed process ID refuses a call. |
| `TestPostgresFixRound` | `test_check_constraints_refuse_a_bad_kind_and_a_bad_digest` | A bad kind or digest aborts with SQLSTATE 23514. Source: https://www.postgresql.org/docs/current/errcodes-appendix.html |
| contract suite | `tests/test_contract_postgres.py` | The store passes the same contract tests as `store.memory`. |
| kill matrix | `test_quick_kill_matrix_passes_on_postgres` | 53 seeded kills end SUCCEEDED or NEEDS_REVIEW. |

### Sample walkthroughs

1. `test_event_update_and_delete_refused`: Run UPDATE on event 1 of R-TRADE-0042. Get SQLSTATE AGC01. The row stays.
2. `test_event_outside_the_chain_refused`: Insert seq 9 after seq 3. Get SQLSTATE AGC01.
3. `test_run_identity_columns_refused`: Change `tenant` of a run to T-OTHER. Get SQLSTATE AGC01.
4. `test_transition_table_equals_model`: Read the SQL transition pairs. Compare them with `TRANSITIONS`. Get equal sets.
5. `test_ended_run_refuses_state_change`: End a run. Set `state` to RUNNING. Get SQLSTATE AGC01.
6. `test_payload_bytes_checked_against_digest`: Insert bytes b"B-77" under a wrong digest. Get an abort.
7. `test_second_migrate_applies_nothing`: Migrate twice. The second call returns 0. The folder holds 3 files.
8. `test_changed_migration_refused`: Set checksum "x" for version 1. Open a store. Get SCHEMA_VERSION_UNKNOWN.
9. `test_newer_database_refused`: Add version 99. Open a store. Get SCHEMA_VERSION_UNKNOWN.
10. `test_body_text_is_canonical_and_chain_verifies`: Write a note with a city "Z\u00fcrich". The body text is canonical JSON. `verify_chain` passes.
11. `test_lease_uses_database_clock`: Claim for 30 s. The lease ends 25 to 30 s after the database time.
12. `test_parallel_claims_over_two_stores_give_distinct_runs`: Make 6 PENDING runs. Six threads claim. Get 6 different run IDs.
13. `test_wrong_tenant_hides_the_run`: Read a run of T-ACME as T-OTHER. Get RUN_NOT_FOUND with the run ID.
14. `test_unreachable_database_gives_store_unavailable`: Open on port 1 with password "secret-pw". Get STORE_UNAVAILABLE. The text has no password.
15. `test_missing_driver_gives_clear_error`: Hide `psycopg`. Open a store. Get STORE_UNAVAILABLE with "install agencovery[postgres]".
16. `test_bad_schema_name_refused`: Open with schema "A;DROP". Get BAD_ARGUMENT.
17. `test_default_schema_makes_no_table_in_public`: Open with no schema. Make a run. Table `agc_runs` is in `agencovery` only.
18. `test_wrong_port_gives_store_unavailable_in_10_seconds`: Open on port 54499. Get STORE_UNAVAILABLE in less than 10 s.
19. `test_connection_has_the_default_timeouts`: Open a connection. `SHOW statement_timeout` gives 30s. `connect_timeout` is 5.
20. `test_slow_statement_is_cancelled_by_the_statement_timeout`: Set the limit to 1 s. Run `pg_sleep(5)`. Get STORE_UNAVAILABLE `QueryCanceled` in less than 4 s.
21. `test_call_after_close_gives_store_unavailable`: Close the store. Call `get_run` for R-TRADE-0042. Get STORE_UNAVAILABLE "closed".
22. `test_event_body_that_is_not_json_gives_clear_codes`: Set the body of seq 1 to "not json" as a superuser. `verify_chain` gives CHAIN_BROKEN.
23. `test_changed_process_id_gives_store_unavailable`: Fake the process ID 1. Call `get_run`. Get STORE_UNAVAILABLE with "fork".
24. `test_check_constraints_refuse_a_bad_kind_and_a_bad_digest`: Insert kind BOGUS. Get SQLSTATE 23514. Insert kind NOTE. It passes.
25. `test_quick_kill_matrix_passes_on_postgres`: Kill 53 runs at the fault points. Each ends SUCCEEDED or NEEDS_REVIEW with 2 bookings or fewer.
