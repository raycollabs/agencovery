# Kafka flow

A consumer reads trades from a simulated Kafka topic (table `kafka_log` and a committed offset). Each message is one Agencovery run with the key `kafka:<trade>` and the revision `trade-book-kafka@v1`. The steps are validate, book, mark BOOKED. The consumer commits the offset after the run ends.

Two kills: one after a booking (before the receipt) and one after the run ends (before the offset commit). Each trade books once.

1. Start a throwaway PostgreSQL: `docker run -d --name agc-flows-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=agc -p 54443:5432 postgres:17`
2. Run: `python -m examples.kafkaflow.run --dsn postgresql://postgres:pw@127.0.0.1:54443/agc`

`PROOF.txt` holds three real runs. The code is in `examples/trade_flows`. The Agencovery store schema is in `docs/sqlite-schema.sql`.
