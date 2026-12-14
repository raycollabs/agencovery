from __future__ import annotations

import multiprocessing
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from bench.kill_matrix import Case, run_case
from helpers import burn

from bench import kill_matrix

DSN = os.environ.get("AGENCOVERY_TEST_PG_DSN")
TIMING = "W2: claimed a run with a valid lease"


@pytest.fixture
def burners() -> Iterator[None]:
    # Sample: Start 8 CPU burners. Run the test. Stop all 8 burners.
    context = multiprocessing.get_context("spawn")
    count = min(8, max((os.cpu_count() or 2) - 2, 1))
    procs = [context.Process(target=burn, daemon=True) for _ in range(count)]
    for proc in procs:
        proc.start()
    try:
        yield
    finally:
        for proc in procs:
            proc.terminate()
            proc.join(10)


@pytest.mark.skipif(DSN is None, reason="AGENCOVERY_TEST_PG_DSN is not set")
class TestShortLease:
    def test_lease_two_under_load_has_no_duplicate_effects(
        self, burners: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: Lease 2 s and 8 CPU burners. Run both zombie cases. A late claim is allowed. A
        # Sample: second booking or an unfenced stale worker is not allowed.
        monkeypatch.setattr(kill_matrix, "LEASE", 2)
        root = Path(tempfile.mkdtemp(prefix="agc-short-", dir=os.environ.get("TMPDIR")))
        try:
            for seed, spec in kill_matrix.ZOMBIES.items():
                row = run_case(Case(seed, "postgres", *spec), root, None)
                bad = [
                    why
                    for why in row["failures"]
                    if why != TIMING
                    and (why.startswith(("polaris2", "polaris3")) or "not fenced" in why)
                ]
                assert bad == [], (seed, row["failures"])
                assert row["lease"] == 2
        finally:
            shutil.rmtree(root, ignore_errors=True)
