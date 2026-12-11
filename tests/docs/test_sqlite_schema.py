import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from dump_sqlite_schema import schema_text  # noqa: E402


class TestSqliteSchemaDoc:
    def test_schema_file_matches_migrations(self) -> None:
        # Sample: Migrate a new file. The text equals docs/sqlite-schema.sql byte for byte.
        stored = (ROOT / "docs" / "sqlite-schema.sql").read_text(encoding="utf-8")
        assert stored == schema_text()
