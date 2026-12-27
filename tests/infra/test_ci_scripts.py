from __future__ import annotations

from pathlib import Path

from infra.kill_watch import seeds_for
from infra.release_check import demo_is_good

ROOT = Path(__file__).resolve().parents[2]


class TestCiScripts:
    def test_kill_matrix_wait_handles_slow_windows_runners(self) -> None:
        # Sample: Read bench.kill_matrix.WAIT. Check the timeout is at least 120 s.
        from bench.kill_matrix import WAIT

        assert WAIT >= 120.0

    def test_mutation_score_from_text_parses_simple_and_percent_lines(self) -> None:
        # Sample: Feed mutmut simple-output progress lines. Score returns 80.0.
        from infra.mutation_job import COUNTER_RE, TARGETS, score_from_text, target_lines

        sample = (
            "0/10  KILLED 0  TIMEOUT 0  SUSPICIOUS 0  SURVIVED 0  SKIPPED 0\r"
            "10/10  KILLED 7  TIMEOUT 1  SUSPICIOUS 0  SURVIVED 2  SKIPPED 0\n"
        )
        assert COUNTER_RE.search(sample) is not None
        assert score_from_text(sample) == 80.0
        assert score_from_text("Mutation score: 75.5%\n") == 75.5
        assert score_from_text("no counters here") is None
        targets = target_lines()
        assert targets
        for relative in targets:
            assert (ROOT / relative).is_file(), f"missing mutation target {relative}"
        assert TARGETS.is_file()

    def test_requirements_dev_lock_matches_ubuntu_ci(self) -> None:
        # Sample: Read infra/requirements-dev.lock. Check it has no Windows-only colorama pin.
        text = (ROOT / "infra" / "requirements-dev.lock").read_text(encoding="utf-8")
        assert "colorama==" not in text

    def test_validate_workflows_passes(self) -> None:
        # Sample: Run infra.validate_workflows.main on repo workflows. Return 0.
        from infra.validate_workflows import main

        assert main([]) == 0

    def test_kill_watch_uses_new_seeds_for_each_run(self) -> None:
        # Sample: Run 1 uses 10000 to 10399. Run 2 starts at 10400. No seed is used two times.
        one, two = seeds_for(1), seeds_for(2)
        assert (one.start, one.stop, two.start) == (10_000, 10_400, 10_400)

    def test_release_check_refuses_a_bad_demo(self) -> None:
        # Sample: 2 bookings pass. 3 bookings fail. Exit 1 fails.
        assert demo_is_good(0, "Broker ledger: 2 bookings")
        assert not demo_is_good(0, "Broker ledger: 3 bookings")
        assert not demo_is_good(1, "Broker ledger: 2 bookings")
