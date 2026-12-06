import sqlite3
from pathlib import Path

from agencovery.model import AgencoveryError, ErrorCode

MIGRATIONS = Path(__file__).parent / "migrations"
BUSY_SECONDS = 30.0


def connect(path: str) -> sqlite3.Connection:
    # Sample: Connect to "agc.db". Get WAL mode, autocommit and foreign keys on.
    try:
        conn = sqlite3.connect(
            path, timeout=BUSY_SECONDS, isolation_level=None, check_same_thread=False
        )
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA foreign_keys = ON")
    except sqlite3.Error as error:
        raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from error
    return conn


def _files() -> list[tuple[int, Path]]:
    # Sample: List "0001_init.sql". Get (1, path).
    found = [(int(p.name.split("_", 1)[0]), p) for p in MIGRATIONS.glob("[0-9]*_*.sql")]
    return sorted(found)


def latest_version() -> int:
    return max((number for number, _ in _files()), default=0)


def _statements(script: str) -> list[str]:
    # Sample: Split "A; B;" into two statements. Keep a ";" inside text.
    found: list[str] = []
    current = ""
    for line in script.splitlines(keepends=True):
        current += line
        if sqlite3.complete_statement(current):
            found.append(current)
            current = ""
    return found


def migrate(conn: sqlite3.Connection) -> int:
    # Sample: Migrate an empty file. Get version 1. Migrate again. Change nothing.
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > latest_version():
                raise AgencoveryError(ErrorCode.SCHEMA_VERSION_UNKNOWN, str(current))
            for number, path in _files():
                if number <= current:
                    continue
                for statement in _statements(path.read_text(encoding="utf-8")):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {number}")
                current = number
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as error:
        raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, type(error).__name__) from error
    return current
