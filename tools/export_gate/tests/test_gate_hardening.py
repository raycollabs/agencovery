from __future__ import annotations

from pathlib import Path
from unittest import mock

from tools.export_gate.cli import main
from tools.export_gate.tests.support import (
    commit_file,
    expect,
    gate_args,
    identity,
    mail,
    outside,
    start_repo,
)

EXTRA = ["--author-name", "New Person", "--author-email", "new" + "@" + "localhost"]


class ExportGateHardening:
    def test_output_history_has_no_secret(self, tmp_path: Path) -> None:
        # Sample: Commit 1 adds a key. Commit 2 removes it. The gate exits 1 and leaves no output.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        secret = "sk-" + ("B" * 30)
        commit_file(source, "src/app.py", f'key = "{secret}"\n', env, "add key")
        commit_file(source, "src/app.py", "key = None\n", env, "remove key")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        report = tmp_path / "report.json"
        code = main(gate_args(source, out, report, deny, salt, EXTRA))
        expect(code == 1, f"exit {code}")
        expect(not out.exists(), "output folder stays")
        expect(secret not in report.read_text(encoding="utf-8"), "report holds the key")

    def test_non_ascii_name_is_exported(self, tmp_path: Path) -> None:
        # Sample: A tracked file named with u-umlaut and .md exports. The exit code is 0.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "\u00fc.md", "booking B-77\n", env, "add file")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        report = tmp_path / "report.json"
        code = main(gate_args(source, out, report, deny, salt, EXTRA))
        expect(code == 0, f"exit {code}")
        expect((out / "\u00fc.md").is_file(), "file is missing")

    def test_internal_error_gives_exit_3_and_no_output(self, tmp_path: Path) -> None:
        # Sample: A source with no commit gives exit 3. The output folder is absent.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        report = tmp_path / "report.json"
        code = main(gate_args(source, out, report, deny, salt, EXTRA))
        expect(code == 3, f"exit {code}")
        expect(not out.exists(), "output folder stays")

    def test_disk_error_removes_output_and_gives_exit_3(self, tmp_path: Path) -> None:
        # Sample: A write raises OSError 28 on commit 2. The output is gone and the exit is 3.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        secret = "sk-" + ("C" * 30)
        commit_file(source, "src/app.py", f'key = "{secret}"\n', env, "add key")
        commit_file(source, "src/app.py", "key = None\n", env, "remove key")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        report = tmp_path / "report.json"
        calls = {"count": 0}
        original = Path.write_bytes

        def failing(self: Path, data: bytes) -> int:
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError(28, "No space left on device")
            return original(self, data)

        with mock.patch.object(Path, "write_bytes", failing):
            code = main(gate_args(source, out, report, deny, salt, EXTRA))
        expect(code == 3, f"exit {code}")
        expect(not out.exists(), "output folder stays")

    def test_report_inside_output_is_refused(self, tmp_path: Path) -> None:
        # Sample: The report path is out/report.json. The gate exits 2 and makes no output.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "README.md", "booking B-77\n", env, "add file")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        code = main(gate_args(source, out, out / "report.json", deny, salt, EXTRA))
        expect(code == 2, f"exit {code}")
        expect(not out.exists(), "output folder exists")

    def test_help_exits_zero(self) -> None:
        # Sample: The argument --help ends with SystemExit code 0. It is not an internal error.
        raised: list[int] = []
        try:
            main(["--help"])
        except SystemExit as exc:
            raised.append(int(exc.code or 0))
        expect(raised == [0], str(raised))
