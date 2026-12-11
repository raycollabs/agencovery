import psycopg

CONSUMER = "trade-book"


class KafkaSource:
    def __init__(self, con: psycopg.Connection) -> None:
        # Sample: Open the simulated topic. The consumer reads from its committed offset.
        self.con = con

    def next_trade(self) -> str | None:
        # Sample: Committed offset 4. Get the trade at offset 4, K-005. At the end get None.
        row = self.con.execute(
            "SELECT l.trade_id FROM kafka_log l JOIN consumer_offset c ON c.consumer = %s "
            "WHERE l.partition = 0 AND l.msg_offset = c.next_offset",
            (CONSUMER,),
        ).fetchone()
        return None if row is None else str(row[0])

    def ack(self, trade_id: str) -> None:
        # Sample: Ack K-005 at offset 4. The offset moves from 4 to 5. A repeat ack changes nothing.
        self.con.execute(
            "UPDATE consumer_offset SET next_offset = l.msg_offset + 1 FROM kafka_log l "
            "WHERE consumer = %s AND l.trade_id = %s "
            "AND consumer_offset.next_offset = l.msg_offset",
            (CONSUMER, trade_id),
        )

    def finished(self) -> bool:
        # Sample: 20 messages and offset 20. Get True.
        row = self.con.execute(
            "SELECT (SELECT next_offset FROM consumer_offset WHERE consumer = %s) >= "
            "(SELECT COUNT(*) FROM kafka_log)",
            (CONSUMER,),
        ).fetchone()
        return bool(row and row[0])


class OutboxSource:
    def __init__(self, con: psycopg.Connection, lease_seconds: int) -> None:
        # Sample: Open the outbox with a 3 s claim lease.
        self.con = con
        self.lease = lease_seconds

    def next_trade(self) -> str | None:
        # Sample: Claim the oldest PENDING row or a CLAIMED row with an ended lease. Get O-008.
        row = self.con.execute(
            "UPDATE trade_outbox SET state = 'CLAIMED', attempts = attempts + 1, "
            "lease_until = clock_timestamp() + make_interval(secs => %s) "
            "WHERE event_id = (SELECT event_id FROM trade_outbox WHERE state = 'PENDING' "
            "OR (state = 'CLAIMED' AND lease_until < clock_timestamp()) "
            "ORDER BY event_id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING trade_id",
            (self.lease,),
        ).fetchone()
        return None if row is None else str(row[0])

    def ack(self, trade_id: str) -> None:
        # Sample: Ack O-008. The row state becomes PUBLISHED.
        self.con.execute(
            "UPDATE trade_outbox SET state = 'PUBLISHED', lease_until = NULL WHERE trade_id = %s",
            (trade_id,),
        )

    def finished(self) -> bool:
        # Sample: Every row is PUBLISHED. Get True.
        row = self.con.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM trade_outbox WHERE state <> 'PUBLISHED')"
        ).fetchone()
        return bool(row and row[0])
