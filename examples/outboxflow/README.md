# Outbox flow

A relay claims rows from a PostgreSQL outbox (`trade_outbox`: PENDING, CLAIMED, PUBLISHED, with a lease). Each row is one Agencovery run with the key `outbox:<trade>` and the revision `trade-book-outbox@v1`. The relay sets PUBLISHED after the run ends. A claimed row returns after its lease ends.

Two kills: one after a booking (before the receipt) and one after the run ends (before PUBLISHED). Each trade books once.

1. Start a throwaway PostgreSQL: `docker run -d --name agc-flows-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=agc -p 54443:5432 postgres:17`
2. Run: `python -m examples.outboxflow.run --dsn postgresql://postgres:pw@127.0.0.1:54443/agc`

`PROOF.txt` holds three real runs. The code is in `examples/trade_flows`. The Agencovery store schema is in `docs/sqlite-schema.sql`.
