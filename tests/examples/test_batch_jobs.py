from pathlib import Path

from examples.batch_jobs.scenario import check_ledger, run_scenario, statuses

from agencovery.engine.status import DONE


class TestScenario:
    def test_ten_runs_five_kills(self, tmp_path: Path) -> None:
        # Sample: Run 10 jobs. Kill 5 at 20 to 90 percent. All 10 end SUCCEEDED with 100 rows.
        lines: list[str] = []
        code = run_scenario(tmp_path, lines.append)
        assert code == 0, "\n".join(lines)
        found = statuses(next(tmp_path.glob("agencovery-jobs-*")))
        assert [s.health for s in found] == [DONE] * 10
        assert sorted(s.generation for s in found) == [1] * 5 + [2] * 5
        assert check_ledger(next(tmp_path.glob("agencovery-jobs-*"))) == (100, 100)

    def test_recovered_run_repeats_no_step(self, tmp_path: Path) -> None:
        # Sample: Job 6 dies at 50 percent. After recovery it holds 10 effects and not 15.
        run_scenario(tmp_path, lambda _line: None)
        found = statuses(next(tmp_path.glob("agencovery-jobs-*")))
        job6 = next(s for s in found if s.code_revision.endswith("06"))
        assert job6.effects_total == 10
        assert job6.resumes == 1
