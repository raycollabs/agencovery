from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from tools.export_gate.cli import build_parser, main
from tools.export_gate.scans import canonical_digest
from tools.export_gate.tests.support import (
    commit_file,
    expect,
    gate_args,
    identity,
    mail,
    outside,
    start_repo,
)


class ExportGateLicence:
    def test_lgpl_dependency_needs_approval(self, tmp_path: Path) -> None:
        # Sample: psycopg with LGPL-3.0-only and an empty exception file exits 1.
        empty = tmp_path / "empty.txt"
        empty.write_text("", encoding="utf-8")
        code, payload = self._run(tmp_path, empty)
        expect(code == 1, f"exit {code}")
        rows = [row for row in payload["licences"] if row["name"] == "psycopg"]
        expect(len(rows) == 1, str(rows))
        expect(rows[0]["status"] == "NEEDS_APPROVAL", rows[0]["status"])

    def test_exception_file_allows_optional_extra(self, tmp_path: Path) -> None:
        # Sample: The same psycopg row with an exception entry exits 0.
        exceptions = tmp_path / "approved.txt"
        exceptions.write_text("psycopg LGPL-3.0-only optional-extra\n", encoding="utf-8")
        code, payload = self._run(tmp_path, exceptions)
        expect(code == 0, f"exit {code}")
        rows = [row for row in payload["licences"] if row["name"] == "psycopg"]
        expect(rows[0]["status"] == "OK", rows[0]["status"])

    def _run(self, tmp_path: Path, exceptions: Path) -> tuple[int, dict[str, Any]]:
        # Sample: Install fake psycopg metadata. Run the gate. Return the code and the report.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        project = '[project]\nname = "sample"\nversion = "0.0.1"\ndependencies = ["psycopg"]\n'
        commit_file(source, "pyproject.toml", project, env, "add project")
        dist = tmp_path / "meta" / "psycopg-3.1.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: psycopg\nVersion: 3.1.0\nLicense: LGPL-3.0-only\n",
            encoding="utf-8",
        )
        import sys

        sys.path.insert(0, str(tmp_path / "meta"))
        try:
            deny, salt = outside(tmp_path)
            report = tmp_path / "report.json"
            code = main(
                gate_args(
                    source,
                    tmp_path / "out",
                    report,
                    deny,
                    salt,
                    [
                        "--author-name",
                        "New Person",
                        "--author-email",
                        mail("new"),
                        "--exceptions",
                        str(exceptions),
                    ],
                )
            )
            payload = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
            return code, payload
        finally:
            sys.path.remove(str(tmp_path / "meta"))


class ExportGateReport:
    def test_report_has_digest_and_commit_ids(self, tmp_path: Path) -> None:
        # Sample: The report holds both commit ids and a digest that matches the body.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "README.md", "hello\n", env, "add readme")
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
        expect(code == 0, f"exit {code}")
        payload = json.loads(report.read_text(encoding="utf-8"))
        digest = payload.pop("digest")
        expect(digest == canonical_digest(payload), digest)
        source_head = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=source,
            text=True,
            capture_output=True,
            shell=False,
            check=False,
        ).stdout.strip()
        clean_head = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=out,
            text=True,
            capture_output=True,
            shell=False,
            check=False,
        ).stdout.strip()
        expect(payload["source_commit"] == source_head, payload["source_commit"])
        expect(payload["clean_head"] == clean_head, payload["clean_head"])
        expect((out / "release" / "scan-report.json").is_file(), "report missing in the copy")

    def test_clean_tree_exits_zero(self, tmp_path: Path) -> None:
        # Sample: A sample project with one readme exits 0.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "README.md", "hello\n", env, "add readme")
        deny, salt = outside(tmp_path)
        code = main(
            gate_args(
                source,
                tmp_path / "out",
                tmp_path / "report.json",
                deny,
                salt,
                ["--author-name", "New Person", "--author-email", mail("new")],
            )
        )
        expect(code == 0, f"exit {code}")


class ExportGateSafety:
    def test_no_push_option_exists(self) -> None:
        # Sample: Read the parser options. push and remote are absent.
        parser = build_parser()
        options: list[str] = []
        for action in parser._actions:
            options.extend(action.option_strings)
        text = " ".join(options)
        expect("--push" not in text, text)
        expect("--remote" not in text, text)

    def test_denylist_inside_source_is_refused(self, tmp_path: Path) -> None:
        # Sample: Put the deny list inside the source. The exit code is 2.
        env = identity("Old Person", mail("old"))
        source = tmp_path / "source"
        start_repo(source, env)
        commit_file(source, "README.md", "hello\n", env, "add readme")
        deny = source / "deny.txt"
        deny.write_text("abc\n", encoding="utf-8")
        salt = tmp_path / "salt.txt"
        salt.write_text("sample-salt", encoding="utf-8")
        code = main(gate_args(source, tmp_path / "out", tmp_path / "report.json", deny, salt, []))
        expect(code == 2, f"exit {code}")
