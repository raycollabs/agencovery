import os
from pathlib import Path

import pytest

pytest.importorskip("psycopg")

from examples.trade_flows.scenario import run_scenario

DSN = os.environ.get("AGENCOVERY_TEST_PG_DSN", "")
needs_pg = pytest.mark.skipif(not DSN, reason="set AGENCOVERY_TEST_PG_DSN")


@needs_pg
class TestTradeFlows:
    def test_both_flows_book_each_trade_once(self, tmp_path: Path) -> None:
        # Sample: 20 Kafka and 20 outbox trades, 4 kills. The broker holds 40 rows. 0 duplicates.
        lines: list[str] = []
        assert run_scenario(tmp_path, DSN, lines.append) == 0, "\n".join(lines)
        assert "Duplicate bookings: 0" in lines

    def test_sources_fully_acked(self, tmp_path: Path) -> None:
        # Sample: After the run the offset is 20, 20 rows are PUBLISHED and 40 trades are BOOKED.
        lines: list[str] = []
        run_scenario(tmp_path, DSN, lines.append)
        assert "Kafka offset: 20 of 20." in lines
        assert "Outbox PUBLISHED: 20 of 20." in lines
        assert "Trades with status BOOKED: 40" in lines

    def test_naive_mode_double_books(self, tmp_path: Path) -> None:
        # Sample: The same 4 kills with random keys and no Agencovery give at least 1 duplicate.
        lines: list[str] = []
        assert run_scenario(tmp_path, DSN, lines.append, naive=True) == 1
        assert "Duplicate bookings: 0" not in lines
