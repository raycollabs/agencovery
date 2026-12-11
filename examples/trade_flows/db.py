import psycopg

TENANT = "T-TRADING"
REV_KAFKA = "trade-book-kafka@v1"
REV_OUTBOX = "trade-book-outbox@v1"
LOT_SIZE = 100
LEASE_SECONDS = 3

DDL = """
CREATE TABLE trade (
    id text PRIMARY KEY, lots integer NOT NULL CHECK (lots <> 0),
    lot_size integer NOT NULL, stored_shares integer NOT NULL,
    status text NOT NULL DEFAULT 'NEW');
CREATE TABLE kafka_log (
    partition integer NOT NULL, msg_offset bigint NOT NULL, trade_id text NOT NULL,
    PRIMARY KEY (partition, msg_offset));
CREATE TABLE consumer_offset (consumer text PRIMARY KEY, next_offset bigint NOT NULL);
CREATE TABLE trade_outbox (
    event_id text PRIMARY KEY, trade_id text NOT NULL,
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','CLAIMED','PUBLISHED')),
    attempts integer NOT NULL DEFAULT 0, lease_until timestamptz);
"""


def connect(dsn: str, schema: str) -> psycopg.Connection:
    # Sample: Open the database with search_path "tf_demo". Tables read as trade and kafka_log.
    return psycopg.connect(dsn, autocommit=True, options=f"-c search_path={schema}")


def reset(dsn: str, schema: str) -> None:
    # Sample: Drop schema tf_demo if it exists. Make it new with 4 empty tables.
    with psycopg.connect(dsn, autocommit=True) as con:
        con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        con.execute(f"CREATE SCHEMA {schema}")
    with connect(dsn, schema) as con:
        con.execute(DDL)


def seed(dsn: str, schema: str, kafka: int, outbox: int) -> None:
    # Sample: Seed 20 and 20. K-001 to K-020 sit in the log. O-001 to O-020 sit in the outbox.
    with connect(dsn, schema) as con:
        con.execute("INSERT INTO consumer_offset VALUES ('trade-book', 0)")
        for n in range(1, kafka + 1):
            trade = f"K-{n:03d}"
            con.execute(
                "INSERT INTO trade (id, lots, lot_size, stored_shares) VALUES (%s,1,%s,%s)",
                (trade, LOT_SIZE, LOT_SIZE),
            )
            con.execute("INSERT INTO kafka_log VALUES (0, %s, %s)", (n - 1, trade))
        for n in range(1, outbox + 1):
            trade = f"O-{n:03d}"
            con.execute(
                "INSERT INTO trade (id, lots, lot_size, stored_shares) VALUES (%s,1,%s,%s)",
                (trade, LOT_SIZE, LOT_SIZE),
            )
            con.execute(
                "INSERT INTO trade_outbox (event_id, trade_id) VALUES (%s, %s)",
                (f"E-{trade}", trade),
            )
