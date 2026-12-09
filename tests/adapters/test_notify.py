from typing import Any

import pytest

from agencovery.adapters.notify import PgNotifyHint
from agencovery.model import AgencoveryError, ErrorCode


class FakeCursor:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...]) -> None:
        self.log.append((sql, params))


class FakeConnection:
    def __init__(self) -> None:
        self.log: list[Any] = []
        self.commits = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.log)

    def commit(self) -> None:
        self.commits += 1


class TestPgNotifyHint:
    def test_hint_sends_the_run_id_only(self) -> None:
        # Sample: Hint for R-TRADE-0042 of T-ACME. The payload is the run id only.
        conn = FakeConnection()
        PgNotifyHint(conn)("T-ACME", "R-TRADE-0042")
        assert conn.log == [("SELECT pg_notify(%s, %s)", ("agencovery_runs", "R-TRADE-0042"))]
        assert conn.commits == 1

    def test_bad_channel_name_is_refused(self) -> None:
        # Sample: Make a hint for channel "a b; drop". It raises BAD_ARGUMENT.
        with pytest.raises(AgencoveryError) as caught:
            PgNotifyHint(FakeConnection(), "a b; drop")
        assert caught.value.code == ErrorCode.BAD_ARGUMENT
