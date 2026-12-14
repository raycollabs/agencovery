from __future__ import annotations

import ast
import csv
import json
import os
from pathlib import Path

import pytest
from bench.benchmark import run_benchmark
from bench.kill_matrix import LEASE
from bench.overhead import measure, model_fraction, run_overhead, summarize

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "bench"
FORBIDDEN = ("socket", "urllib", "http", "requests", "httpx", "openai", "anthropic")


class OverheadTests:
    def test_overhead_writes_raw_csv_and_json_with_commit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: Write 20 effects on 2 stores. The CSV has 40 rows. The JSON names commit c0ffee.
        monkeypatch.delenv("AGENCOVERY_TEST_PG_DSN", raising=False)
        body = run_overhead(tmp_path, 20, "c0ffee")
        with (tmp_path / "overhead.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 40
        assert list(rows[0]) == ["store", "effect", "intent_us", "receipt_us"]
        saved = json.loads((tmp_path / "overhead.json").read_text(encoding="utf-8"))
        assert saved["commit"] == "c0ffee" == body["commit"]
        assert set(saved["stores"]) == {"memory", "sqlite"}
        assert saved["environment"]["postgres"].startswith("SKIPPED")
        assert list(tmp_path.glob("agc-overhead-*")) == []

    @pytest.mark.parametrize("kind", ["memory", "sqlite"])
    def test_percentiles_are_ordered_and_bytes_are_counted(self, kind: str, tmp_path: Path) -> None:
        # Sample: Write 30 effects. The p50 of the intent is at most p95. The log has bytes.
        rows = measure(kind, 30, tmp_path)
        summary = summarize(rows, 30)
        for name in ("intent_us", "receipt_us", "pair_us"):
            assert 0 < summary[name]["p50"] <= summary[name]["p95"]
        assert summary["log_bytes_per_effect"] > 100

    def test_model_share_uses_the_scripted_delay_only(self) -> None:
        # Sample: Overhead 300 us for 10 calls of 800 ms. The model share is 0.999625.
        assert model_fraction(300.0) == pytest.approx(0.999625, abs=1e-6)
        assert model_fraction(0.0) == 1.0

    def test_overhead_refuses_a_provider_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: Set OPENAI_API_KEY. The overhead run raises. No file is written.
        monkeypatch.setenv("OPENAI_API_KEY", "fake-value")
        with pytest.raises(RuntimeError):
            run_overhead(tmp_path, 5, "x")
        assert list(tmp_path.iterdir()) == []


class BenchmarkTests:
    def test_benchmark_summary_holds_the_plan_measures(self, tmp_path: Path) -> None:
        # Sample: Run 10 seeds and 20 effects. The summary has recovery rate 1.0 and no duplicate.
        body = run_benchmark(tmp_path, 10, 20, "c0ffee")
        assert body["recovery_rate"] == 1.0
        assert body["duplicate_bookings"] == 0 and body["polaris_failures"] == 0
        assert body["resume_seconds"]["p50"] <= body["resume_seconds"]["p95"]
        assert body["inputs"]["lease_seconds"] == LEASE
        saved = json.loads((tmp_path / "benchmark.json").read_text(encoding="utf-8"))
        assert saved["commit"] == "c0ffee"
        assert {p.name for p in tmp_path.iterdir()} == {
            "benchmark.json",
            "kill_matrix.csv",
            "kill_matrix.json",
            "overhead.csv",
            "overhead.json",
        }

    def test_benchmark_code_imports_no_network_or_model_client(self) -> None:
        # Sample: Parse each file in bench. No import of socket, http, openai or anthropic.
        found: list[str] = []
        for path in sorted(BENCH.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                found += [f"{path.name}:{n}" for n in names if n.split(".")[0] in FORBIDDEN]
        assert found == []

    def test_readme_gives_the_repeat_steps_and_the_repeat_rule(self) -> None:
        # Sample: Read bench/README.md. It names the command, the 20% rule and no other product.
        text = (BENCH / "README.md").read_text(encoding="utf-8")
        assert "python -m bench.benchmark" in text
        assert "within 20%" in text
        assert "no number for other products" in text


class OverheadPostgresTests:
    def test_overhead_adds_postgres_when_the_test_server_is_set(self, tmp_path: Path) -> None:
        # Sample: Set the test DSN. Write 10 effects. The JSON has 3 stores with postgres measured.
        if not os.environ.get("AGENCOVERY_TEST_PG_DSN"):
            pytest.skip("no PostgreSQL test server")
        body = run_overhead(tmp_path, 10, "c0ffee")
        assert set(body["stores"]) == {"memory", "sqlite", "postgres"}
        assert body["environment"]["postgres"] == "measured"
