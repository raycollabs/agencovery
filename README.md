# Agencovery

Agencovery is a Python library that gives crash recovery to AI agent runs. A run keeps an append-only event log. After a crash, a new worker claims the run, reads the log and continues. An effect with an unknown outcome is not repeated without a check.

## Status

- Version: 0.0.0.dev0. Pre-alpha. The phase 1 code is complete and reviewed. It is not released.
- No package is published. This repository is private.
- The API can change without notice.
- Facts about other tools in `docs/comparison.md` are UNVERIFIED.
- Supported versions (target): Python 3.11 to 3.13, PostgreSQL 15 to 17, SQLite of those Python builds.

## What the repository holds

- Run model, ports and an in-memory store.
- Stores: SQLite and PostgreSQL (optional extra `postgres`).
- Engine: lease, effects, checkpoint, recovery and sweep.
- Modules: snapshot, filesystem blob store, redaction, generic adapter and a command line tool.
- Demo: `examples/trade_booking`. See `docs/demo.md`.
- Documents: `docs/` (concepts, guarantees, stores, threat model and one page for each module).

## Checks

Run all repository checks with one command:

```bash
python .github/scripts/run_checks.py
```

The checks are: lint, format, type check, comment lint, secret scan, name scan and tests. The PostgreSQL tests skip when `AGENCOVERY_TEST_PG_DSN` is not set.

## Licence

Apache-2.0. See `LICENSE` and `NOTICE`.
