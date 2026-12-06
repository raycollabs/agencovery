from __future__ import annotations

import argparse
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from tools.export_gate.history import git, replay, require_git
from tools.export_gate.scans import (
    PACKAGE,
    canonical_digest,
    dependency_names,
    licence_rows,
    load_exceptions,
    load_lines,
    name_findings,
    secret_findings,
)

NEXT_STEP = "Review the report. Ask the user to approve the publication."
DEFAULT_NAME = "Export Gate"


def default_email() -> str:
    # Sample: Build the neutral email. Print it when the flags are absent.
    return "export" + "@" + "localhost"


def build_parser() -> argparse.ArgumentParser:
    # Sample: Parse --source and --out. The parser has no push option.
    parser = argparse.ArgumentParser(prog="python -m tools.export_gate")
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--denylist", required=True)
    parser.add_argument("--salt-file", required=True)
    parser.add_argument("--exceptions")
    parser.add_argument("--author-name")
    parser.add_argument("--author-email")
    parser.add_argument("--squash", action="store_true")
    return parser


def inside(path: Path, root: Path) -> bool:
    # Sample: A file under the source returns True. A file in the parent returns False.
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def text_of(path: Path) -> str | None:
    # Sample: Read a text file. A file with a zero byte returns None.
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def comment_lint(root: Path, source_commit: str) -> list[dict[str, object]]:
    # Sample: A Python file with "# note" returns one comment finding.
    script = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "comment_lint.py"
    if not script.is_file():
        return [
            {
                "scan": "comment",
                "source_commit": source_commit,
                "path": "",
                "line": 0,
                "detail": "comment_lint.py is missing",
            }
        ]
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(script), str(root)],
        text=True,
        capture_output=True,
        shell=False,
        check=False,
    )
    found: list[dict[str, object]] = []
    for line in completed.stdout.splitlines():
        if line.startswith("comment-lint:"):
            continue
        path_text, separator, rest = line.partition(":")
        if separator == "" or not rest:
            continue
        number, _, _detail = rest.partition(":")
        if not number.isdigit():
            continue
        found.append(
            {
                "scan": "comment",
                "source_commit": source_commit,
                "path": path_text.replace("\\", "/"),
                "line": int(number),
                "detail": "comment",
            }
        )
    if completed.returncode not in (0, 1):
        found.append(
            {
                "scan": "comment",
                "source_commit": source_commit,
                "path": "",
                "line": 0,
                "detail": f"comment_lint exit {completed.returncode}",
            }
        )
    return found


def scan_tree(
    root: Path, source_commit: str, denylist: frozenset[str], salt: bytes
) -> list[dict[str, object]]:
    # Sample: A doc line with a drive path returns one path finding.
    found: list[dict[str, object]] = []
    for path in root.rglob("*"):
        if ".git" in path.parts or not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        text = text_of(path)
        if text is None:
            continue
        for number, detail in secret_findings(relative, text):
            found.append(
                {
                    "scan": "secret",
                    "source_commit": source_commit,
                    "path": relative,
                    "line": number,
                    "detail": detail,
                }
            )
        for number, detail in name_findings(relative, text, denylist, salt):
            kind = "path" if detail.endswith("-path") else "name"
            found.append(
                {
                    "scan": kind,
                    "source_commit": source_commit,
                    "path": relative,
                    "line": number,
                    "detail": detail,
                }
            )
    found.extend(comment_lint(root, source_commit))
    return found


def write_report(out: Path, report_path: Path, body: dict[str, object]) -> None:
    # Sample: Write release/scan-report.json. Copy the same bytes to the report path.
    payload = dict(body)
    payload["digest"] = canonical_digest(body)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    destination = out / "release" / "scan-report.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(text, encoding="utf-8")


INTERNAL_ERROR = 3


def remove_tree(path: Path) -> None:
    # Sample: Delete a folder with read-only git object files. The folder is gone.
    def unlock(function: object, target: str, _info: object) -> None:
        Path(target).chmod(stat.S_IWRITE)
        function(target)  # type: ignore[operator]

    shutil.rmtree(path, onerror=unlock)


def main(argv: list[str]) -> int:
    # Sample: An internal git error removes the output folder and returns 3.
    created: list[Path] = []
    try:
        return run(argv, created)
    except BaseException as exc:
        for path in created:
            if path.exists():
                remove_tree(path)
        if isinstance(exc, KeyboardInterrupt | SystemExit):
            raise
        print(f"export gate internal error: {type(exc).__name__}")
        return INTERNAL_ERROR


def run(argv: list[str], created: list[Path]) -> int:
    # Sample: A dirty source returns 2 and creates no output directory.
    parser = build_parser()
    args = parser.parse_args(argv)
    source = Path(args.source).resolve()
    out = Path(args.out).resolve()
    denylist_path = Path(args.denylist).resolve()
    salt_path = Path(args.salt_file).resolve()
    author_name = args.author_name or DEFAULT_NAME
    author_email = args.author_email or default_email()
    if not args.author_name or not args.author_email:
        print(f"author-name={author_name}")
        print(f"author-email={author_email}")
    if out.exists():
        print("export gate refuses an existing output path")
        return 2
    if inside(Path(args.report).resolve(), out):
        print("export gate refuses a report path inside the output")
        return 2
    if not denylist_path.is_file():
        print("export gate refuses a missing deny list")
        return 2
    if inside(denylist_path, source):
        print("export gate refuses a deny list inside the source")
        return 2
    if not salt_path.is_file() or inside(salt_path, source):
        print("export gate refuses a salt file inside the source or a missing salt file")
        return 2
    probe = git(["rev-parse", "--is-inside-work-tree"], source)
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        print("export gate refuses a source that is not a git repository")
        return 2
    if require_git(git(["status", "--porcelain"], source), "status").strip():
        print("export gate refuses a dirty tree")
        return 2
    patterns = load_lines(PACKAGE / "refused_paths.txt")
    created.append(out)
    new_commits, blocked = replay(source, out, patterns, author_name, author_email, args.squash)
    source_ids = require_git(
        git(["rev-list", "--reverse", "HEAD"], source), "rev-list"
    ).splitlines()
    if args.squash:
        source_ids = source_ids[-1:]
    denylist = frozenset(line.lower() for line in load_lines(denylist_path))
    salt = salt_path.read_bytes()
    findings: list[dict[str, object]] = []
    seen: set[tuple[object, object, object]] = set()
    for item in blocked:
        key = (item["path"], item["detail"], item["scan"])
        if key in seen:
            continue
        seen.add(key)
        findings.append(item)
    for new_commit, source_commit in zip(new_commits, source_ids, strict=True):
        require_git(git(["checkout", "--force", new_commit], out), "checkout")
        findings.extend(scan_tree(out, source_commit, denylist, salt))
    require_git(git(["checkout", "--force", "export"], out), "checkout-branch")
    exceptions_path = (
        Path(args.exceptions) if args.exceptions else PACKAGE / "approved_exceptions.txt"
    )
    permitted = set(load_lines(PACKAGE / "permitted_licences.txt"))
    licences = licence_rows(dependency_names(out), load_exceptions(exceptions_path), permitted)
    counts: dict[str, int] = {}
    for item in findings:
        name = str(item["scan"])
        counts[name] = counts.get(name, 0) + 1
    counts["needs_approval"] = sum(1 for row in licences if row["status"] == "NEEDS_APPROVAL")
    source_head = require_git(git(["rev-parse", "HEAD"], source), "source-head").strip()
    clean_head = require_git(git(["rev-parse", "HEAD"], out), "clean-head").strip()
    git_version = require_git(git(["--version"], source), "version").strip()
    body: dict[str, object] = {
        "clean_head": clean_head,
        "counts": counts,
        "findings": findings,
        "licences": licences,
        "source_commit": source_head,
        "tool": {"git": git_version, "python": sys.version.split()[0]},
    }
    write_report(out, Path(args.report), body)
    if findings:
        remove_tree(out)
    for item in findings:
        print(f"{item['scan']} {item['path']} {item['line']} {item['detail']}")
    for row in licences:
        if row["status"] != "OK":
            print(f"licence {row['name']} {row['licence']} {row['status']}")
    print(NEXT_STEP)
    if findings or counts["needs_approval"]:
        return 1
    return 0
