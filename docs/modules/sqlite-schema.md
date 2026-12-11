# SQLite schema

The file `docs/sqlite-schema.sql` holds the schema after all migrations (`PRAGMA user_version` is 4). A test compares the file with the schema that a new store creates. Rebuild the file with `python tools/dump_sqlite_schema.py docs/sqlite-schema.sql`.

| Table | Content |
|---|---|
| `runs` | One row for each run: state, generation, owner, lease, code revision, budget, request key. |
| `events` | The append-only event log with the hash chain. Update and delete raise an error. |
| `effects` | One row for each effect attempt: safety class, state INTENT, RECEIPTED or RESOLVED, outcome, charge. |
| `checkpoints` | The state payload digest and the workspace snapshot digest for each checkpoint. |
| `payloads` | Stored payloads by digest. A purge keeps the digest and removes the bytes. |
| `cache_entries` | The model-call cache. |
| `purge_audit` | A record of each payload purge. |

## Look at a store

- List runs: `agencovery status --store sqlite:///PATH/agc.db`
- One run: `agencovery inspect --store sqlite:///PATH/agc.db --tenant T-TRADING R-...`
- Raw SQL: `sqlite3 PATH/agc.db "SELECT run_id, state, code_revision FROM runs"` (read only).

The example flows keep the order data in PostgreSQL: `trade`, `kafka_log`, `consumer_offset` and `trade_outbox`. Agencovery keeps only the run data in SQLite.
