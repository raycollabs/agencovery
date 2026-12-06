from __future__ import annotations

import subprocess
from pathlib import Path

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


class ExportGateInput:
    def test_dirty_tree_is_refused(self, tmp_path: Path) -> None:
        # Sample: Add an uncommitted file. The exit code is 2. The output path is absent.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "README.md", "hello\n", env, "add readme")
        (source / "extra.txt").write_text("dirty\n", encoding="utf-8")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        code = main(gate_args(source, out, tmp_path / "report.json", deny, salt, []))
        expect(code == 2, f"exit {code}")
        expect(not out.exists(), "output exists")


class ExportGateCopy:
    def test_refused_paths_are_not_copied(self, tmp_path: Path) -> None:
        # Sample: Commit a key file, a private file and an env file. They are absent.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "README.md", "hello\n", env, "add readme")
        commit_file(source, "set-openai-key.cmd", "echo sample\n", env, "add cmd")
        commit_file(source, "private/keys.txt", "sample\n", env, "add private")
        commit_file(source, ".env.local", "sample\n", env, "add env")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        code = main(
            gate_args(
                source,
                out,
                tmp_path / "report.json",
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 0, f"exit {code}")
        expect(not (out / "set-openai-key.cmd").exists(), "cmd copied")
        expect(not (out / "private" / "keys.txt").exists(), "private copied")
        expect(not (out / ".env.local").exists(), "env copied")
        expect((out / "README.md").is_file(), "readme missing")

    def test_old_author_identity_is_not_copied(self, tmp_path: Path) -> None:
        # Sample: The source author is Old Person. The copy log shows only New Person.
        old = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, old)
        commit_file(source, "README.md", "hello\n", old, "add readme")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        new_mail = mail("new")
        code = main(
            gate_args(
                source,
                out,
                tmp_path / "report.json",
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", new_mail],
            )
        )
        expect(code == 0, f"exit {code}")
        log = subprocess.run(
            ["git", "log", "--format=%an %ae"],  # noqa: S607
            cwd=out,
            text=True,
            capture_output=True,
            shell=False,
            check=False,
        )
        expect(log.returncode == 0, "log failed")
        expect(log.stdout.strip() == f"New Person {new_mail}", log.stdout)
        expect("Old Person" not in log.stdout, log.stdout)
