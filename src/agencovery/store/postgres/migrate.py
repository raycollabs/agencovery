import hashlib
import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

from agencovery.model import AgencoveryError, ErrorCode

MIGRATION_LOCK = 4_700_117_001
NAME_PATTERN = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


def load_migrations() -> list[Migration]:
    # Sample: Read the folder with 0001_tables.sql and 0002_guards.sql. Get versions 1 and 2.
    found: list[Migration] = []
    for item in files("agencovery.store.postgres").joinpath("migrations").iterdir():
        match = NAME_PATTERN.fullmatch(item.name)
        if match is None:
            continue
        sql = item.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        found.append(Migration(int(match.group(1)), match.group(2), sql, checksum))
    found.sort(key=lambda m: m.version)
    versions = [m.version for m in found]
    if versions != list(range(1, len(found) + 1)):
        raise AgencoveryError(ErrorCode.SCHEMA_VERSION_UNKNOWN, "migration numbers have a gap")
    return found


def apply_migrations(conn: Any, schema: str) -> int:
    # Sample: Apply to an empty database. Get 2. Apply again. Get 0. A changed file gives an error.
    known = load_migrations()
    applied_now = 0
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
        encoding = conn.execute("SHOW server_encoding").fetchone()["server_encoding"]
        if encoding != "UTF8":
            raise AgencoveryError(ErrorCode.STORE_UNAVAILABLE, "database encoding is not UTF8")
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS agc_migrations ("
            "version integer PRIMARY KEY, name text NOT NULL, checksum text NOT NULL, "
            "applied_at timestamptz NOT NULL DEFAULT clock_timestamp())"
        )
        done = {
            row["version"]: row["checksum"]
            for row in conn.execute("SELECT version, checksum FROM agc_migrations").fetchall()
        }
        if done and max(done) > len(known):
            raise AgencoveryError(ErrorCode.SCHEMA_VERSION_UNKNOWN, str(max(done)))
        for migration in known:
            if migration.version in done:
                if done[migration.version] != migration.checksum:
                    raise AgencoveryError(
                        ErrorCode.SCHEMA_VERSION_UNKNOWN, f"migration {migration.version} changed"
                    )
                continue
            conn.execute(migration.sql)
            conn.execute(
                "INSERT INTO agc_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                (migration.version, migration.name, migration.checksum),
            )
            applied_now += 1
    return applied_now
