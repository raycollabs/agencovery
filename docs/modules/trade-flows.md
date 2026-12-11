# Example: two trade booking flows

This example runs two flows on one Agencovery store. Each flow books trades at a broker. A worker dies in each flow at two points. No trade books twice.

## The flows

| Flow | Source | Ack | Code revision | Request key |
|---|---|---|---|---|
| Kafka consumer (simulated) | Table `kafka_log` with a committed offset in `consumer_offset` | Commit the next offset | `trade-book-kafka@v1` | `kafka:<trade>` |
| PostgreSQL outbox relay | Table `trade_outbox` with PENDING, CLAIMED, PUBLISHED and a lease | Set PUBLISHED | `trade-book-outbox@v1` | `outbox:<trade>` |

The Kafka flow is a simulation. The log table and the committed offset give the same at-least-once rule as a consumer group. A real broker needs a separate test. The table shapes follow a common trade table and the transactional outbox pattern. The example uses a throwaway PostgreSQL and touches no other database.

## One run for each trade

Each trade is one Agencovery run. The three steps are:

1. `validate` (PURE_READ): read the trade and check lots times lot size equals shares.
2. `book` (EXTERNAL_IDEMPOTENT): book at the broker with the effect key of the step.
3. `mark` (LOCAL_WRITE): set the trade status to BOOKED.

The run writes progress notes 1 of 3, 2 of 3 and 3 of 3 and one checkpoint after the booking.

## Crash points

| Point | After the kill |
|---|---|
| after-book | The broker has the booking and the run has no receipt. The new worker books again with the same key. The broker returns the first row. |
| before-ack | The run is SUCCEEDED but the source is not acked. The source delivers the trade again. The worker finds the SUCCEEDED run and only acks. |

## Run it

1. Start a throwaway PostgreSQL: `docker run -d --name agc-flows-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=agc -p 54443:5432 postgres:17`
2. `python -m examples.trade_flows.scenario --dsn postgresql://postgres:pw@127.0.0.1:54443/agc`
3. Add `--naive` for the same kills with no Agencovery. A redelivery books the trade again with a new key.

Expected: with Agencovery 40 trades give 40 broker rows. With `--naive` the 4 kills give 4 duplicates.

The scenario prints the store URL. Open it with `agencovery dashboard --tenant T-TRADING` to see both flows in one table.
