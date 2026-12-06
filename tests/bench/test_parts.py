import ast
import csv
import json
import multiprocessing
import os
from pathlib import Path

import pytest
from bench.fake_broker import FakeBroker, book_in_child
from bench.report import refuse_if_provider_key, write_csv, write_summary
from bench.scripted_model import ScriptedModel

REPLIES = ["book lot-1 of 100 shares", "book lot-2 of 100 shares"]


class Broker:
    def test_booking_with_same_key_is_recorded_once(self, tmp_path: Path) -> None:
        # Sample: Keys on. Book lot-1 with key B-77:lot-1 two times. One row. Both ids match.
        broker = FakeBroker(tmp_path / "ledger.sqlite", keys_supported=True)
        first = broker.book(key="B-77:lot-1", lot="lot-1", shares=100, tenant="T-ACME")
        second = broker.book(key="B-77:lot-1", lot="lot-1", shares=100, tenant="T-ACME")
        assert first == second
        assert broker.row_count() == 1

    def test_keys_off_records_two_bookings(self, tmp_path: Path) -> None:
        # Sample: Keys off. Book lot-1 two times with key B-77:lot-1. The ledger has 2 rows.
        broker = FakeBroker(tmp_path / "ledger.sqlite", keys_supported=False)
        broker.book(key="B-77:lot-1", lot="lot-1", shares=100, tenant="T-ACME")
        broker.book(key="B-77:lot-1", lot="lot-1", shares=100, tenant="T-ACME")
        assert broker.row_count() == 2

    def test_probe_returns_booking_or_none(self, tmp_path: Path) -> None:
        # Sample: Probe B-77:lot-1 after one book. Get lot-1. Probe B-77:missing. Get None.
        broker = FakeBroker(tmp_path / "ledger.sqlite", keys_supported=True)
        booking_id = broker.book(key="B-77:lot-1", lot="lot-1", shares=100, tenant="T-ACME")
        found = broker.probe("B-77:lot-1")
        assert found is not None
        assert found["id"] == booking_id
        assert found["lot"] == "lot-1"
        assert found["tenant"] == "T-ACME"
        assert broker.probe("B-77:missing") is None

    def test_two_processes_share_one_ledger(self, tmp_path: Path) -> None:
        # Sample: Spawn two processes. Both book key B-77:lot-1. The ledger has 1 row.
        path = tmp_path / "ledger.sqlite"
        FakeBroker(path, keys_supported=True)
        root = str(Path(__file__).resolve().parents[2])
        prior = os.environ.get("PYTHONPATH", "")
        os.environ["PYTHONPATH"] = os.pathsep.join([root, prior]) if prior else root
        ctx = multiprocessing.get_context("spawn")
        args = (str(path), "B-77:lot-1", "lot-1")
        first = ctx.Process(target=book_in_child, args=args)
        second = ctx.Process(target=book_in_child, args=args)
        first.start()
        second.start()
        first.join(10)
        second.join(10)
        assert first.exitcode == 0
        assert second.exitcode == 0
        assert FakeBroker(path, keys_supported=True).row_count() == 1


class Model:
    def test_same_seed_gives_same_replies_and_delays(self) -> None:
        # Sample: Two models with seed 7 and profile seeded. run(4) returns the same pairs.
        left = ScriptedModel(REPLIES, 7, "seeded").run(4)
        right = ScriptedModel(REPLIES, 7, "seeded").run(4)
        assert left == right
        assert [pair[0] for pair in left] == [REPLIES[0], REPLIES[1], REPLIES[0], REPLIES[1]]
        fixed = ScriptedModel(REPLIES, 7, "fixed", delay_ms=15).run(2)
        assert [pair[1] for pair in fixed] == [15, 15]

    def test_model_has_no_network_import(self) -> None:
        # Sample: Parse bench/scripted_model.py. No import name is socket, http, urllib or requests.
        path = Path(__file__).resolve().parents[2] / "bench" / "scripted_model.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.extend(alias.name.split(".")[0] for alias in node.names)
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                names.append(node.module.split(".")[0])
        banned = {"socket", "http", "urllib", "requests"}
        assert banned.isdisjoint(names)


class Report:
    def test_csv_has_one_row_for_each_seed(self, tmp_path: Path) -> None:
        # Sample: Write seeds 1, 2 and 3 for booking B-77. The CSV has 3 data rows and 6 columns.
        rows = [
            {
                "seed": seed,
                "store": "memory",
                "fault_point": "AFTER_INTENT",
                "end_state": "SUCCEEDED",
                "broker_count": 1,
                "resume_seconds": seed,
            }
            for seed in (1, 2, 3)
        ]
        path = tmp_path / "runs.csv"
        write_csv(path, rows)
        with path.open(encoding="utf-8", newline="") as handle:
            found = list(csv.reader(handle))
        assert found[0] == [
            "seed",
            "store",
            "fault_point",
            "end_state",
            "broker_count",
            "resume_seconds",
        ]
        assert len(found) == 4

    def test_summary_has_p50_p95_and_counts(self, tmp_path: Path) -> None:
        # Sample: Resume times 1, 2, 3, 4. The summary p50 is 2.5 and the p95 is 3.85.
        rows = [
            {
                "seed": index,
                "store": "memory",
                "fault_point": "AFTER_RECEIPT",
                "end_state": "SUCCEEDED" if index < 4 else "FAILED",
                "broker_count": 1,
                "resume_seconds": index,
            }
            for index in (1, 2, 3, 4)
        ]
        path = tmp_path / "summary.json"
        write_summary(path, rows, commit="ab" * 32)
        body = json.loads(path.read_text(encoding="utf-8"))
        assert body["p50"] == 2.5
        assert body["p95"] == 3.85
        assert body["counts"] == {"SUCCEEDED": 3, "FAILED": 1}
        assert body["commit"] == "ab" * 32

    def test_provider_key_variable_stops_the_run(self) -> None:
        # Sample: Set DEEPSEEK_API_KEY to FAKE-1. The call raises. The text does not contain FAKE-1.
        value = "FAKE" + "-1"
        with pytest.raises(RuntimeError) as caught:
            refuse_if_provider_key({"DEEPSEEK_API_KEY": value})
        assert value not in str(caught.value)
        refuse_if_provider_key({"DEEPSEEK_API_KEY": ""})
