import sqlite3
import sys
import tempfile
from pathlib import Path

from agencovery.store.sqlite import SqliteStore


def schema_text() -> str:
    # Sample: Migrate a new file. Get each CREATE statement of the store, sorted by name.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "agc.db"
        SqliteStore(str(path)).close()
        con = sqlite3.connect(str(path))
        try:
            rows = con.execute(
                "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
                "AND name NOT LIKE 'sqlite_%' ORDER BY type DESC, name"
            ).fetchall()
        finally:
            con.close()
    lines = [f"{sql};" for _kind, _name, sql in rows]
    return "\n\n".join(lines) + "\n"


if __name__ == "__main__":
    # Sample: Run the tool with docs/sqlite-schema.sql. The file holds the schema.
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if target is None:
        print(schema_text(), end="")
    else:
        target.write_text(schema_text(), encoding="utf-8", newline="\n")
