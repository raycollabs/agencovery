from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from tools.export_gate.cli import main
from tools.export_gate.scans import token_digest
from tools.export_gate.tests.support import (
    commit_file,
    drive_line,
    expect,
    gate_args,
    identity,
    mail,
    outside,
    start_repo,
)


class ExportGateScan:
    def test_secret_in_old_commit_is_found(self, tmp_path: Path) -> None:
        # Sample: Commit 1 adds a secret. Commit 2 removes it. The scan reports 1 finding.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        secret = "sk-" + ("A" * 20)
        commit_file(source, "src/app.py", f'key = "{secret}"\n', env, "add key")
        commit_file(source, "src/app.py", "key = None\n", env, "remove key")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        report = tmp_path / "report.json"
        code = main(
            gate_args(
                source,
                out,
                report,
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 1, f"exit {code}")
        payload = json.loads(report.read_text(encoding="utf-8"))
        secrets = [item for item in payload["findings"] if item["scan"] == "secret"]
        expect(len(secrets) == 1, str(len(secrets)))
        first = subprocess.run(
            ["git", "rev-list", "--reverse", "HEAD"],  # noqa: S607
            cwd=source,
            text=True,
            capture_output=True,
            shell=False,
            check=False,
        )
        expect(
            secrets[0]["source_commit"] == first.stdout.splitlines()[0], secrets[0]["source_commit"]
        )

    def test_fake_key_passes(self, tmp_path: Path) -> None:
        # Sample: A value with the prefix FAKE- gives no finding. The exit code is 0.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        value = "FAKE-sk-" + ("B" * 20)
        sample = "FAKE-" + ("c" * 13)
        text = f'key = "{value}"\n' + f'token = "{sample}"\n'
        commit_file(source, "src/app.py", text, env, "add fake")
        deny, salt = outside(tmp_path)
        report = tmp_path / "report.json"
        code = main(
            gate_args(
                source,
                tmp_path / "out",
                report,
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 0, f"exit {code}")
        payload = json.loads(report.read_text(encoding="utf-8"))
        expect(payload["findings"] == [], str(payload["findings"]))

    def test_private_token_is_never_printed(self, tmp_path: Path, capsys: object) -> None:
        # Sample: The report and the console show the hash prefix. They do not show the token.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        token = "zzsample" + "tokenqq"
        commit_file(source, "docs/note.md", token + "\n", env, "add note")
        salt = tmp_path / "salt.txt"
        salt.write_bytes(b"sample-salt")
        digest = token_digest(salt.read_bytes(), token)
        deny = tmp_path / "deny.txt"
        deny.write_text(digest + "\n", encoding="utf-8")
        report = tmp_path / "report.json"
        code = main(
            gate_args(
                source,
                tmp_path / "out",
                report,
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 1, f"exit {code}")
        text = report.read_text(encoding="utf-8") + capsys.readouterr().out  # type: ignore[attr-defined]
        expect(token not in text, "token printed")
        expect(digest[:12] in text, "prefix missing")

    def test_absolute_path_is_found(self, tmp_path: Path) -> None:
        # Sample: A doc line with drive D and plans gives one finding with the file and the line.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "docs/note.md", "see " + drive_line() + "\n", env, "add path")
        deny, salt = outside(tmp_path)
        report = tmp_path / "report.json"
        code = main(
            gate_args(
                source,
                tmp_path / "out",
                report,
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 1, f"exit {code}")
        payload = json.loads(report.read_text(encoding="utf-8"))
        paths = [item for item in payload["findings"] if item["scan"] == "path"]
        expect(len(paths) == 1, str(paths))
        expect(paths[0]["path"] == "docs/note.md", paths[0]["path"])
        expect(paths[0]["line"] == 1, str(paths[0]["line"]))

    def test_binary_and_archive_are_found(self, tmp_path: Path) -> None:
        # Sample: Commit notes.zip outside tests/fixtures. The report has one archive finding.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "notes.zip", "sample\n", env, "add zip")
        deny, salt = outside(tmp_path)
        out = tmp_path / "out"
        report = tmp_path / "report.json"
        code = main(
            gate_args(
                source,
                out,
                report,
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 1, f"exit {code}")
        payload = json.loads(report.read_text(encoding="utf-8"))
        files = [item for item in payload["findings"] if item["scan"] == "file"]
        expect(len(files) == 1, str(files))
        expect(files[0]["detail"] == "archive", files[0]["detail"])
        expect(not (out / "notes.zip").exists(), "zip copied")


class ExportGateLicence:
    def test_package_without_licence_text_gives_empty_licence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Sample: A package has no License field. licence_of returns "". The row says UNKNOWN.
        from tools.export_gate import scans

        class Dist:
            metadata: dict[str, str] = {"Name": "sample-package"}  # noqa: RUF012

        monkeypatch.setattr(scans, "distributions", lambda: [Dist()])
        rows = scans.licence_rows(["sample-package"], [], {"MIT"})
        expect(scans.licence_of("sample-package") == "", "licence")
        expect(rows[0]["licence"] == "UNKNOWN", "row licence")
        expect(rows[0]["status"] == "NEEDS_APPROVAL", "row status")

    def test_exception_holds_a_licence_with_spaces(self, tmp_path: Path) -> None:
        # Sample: The file has "packaging Apache-2.0_OR_BSD-2-Clause dev". The pin has spaces.
        from tools.export_gate import scans

        path = tmp_path / "exceptions.txt"
        path.write_text("packaging Apache-2.0_OR_BSD-2-Clause dev\n", encoding="utf-8")
        pairs = scans.load_exceptions(path)
        expect(pairs == [("packaging", "Apache-2.0 OR BSD-2-Clause")], "pairs")
