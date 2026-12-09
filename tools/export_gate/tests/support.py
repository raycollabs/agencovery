from __future__ import annotations

import os
import subprocess
from pathlib import Path


def expect(ok: bool, detail: str) -> None:
    # Sample: expect(1 == 1, "count"). The call returns.
    if not ok:
        raise RuntimeError(detail)


def mail(local: str) -> str:
    # Sample: mail("old") returns a local address with no literal at-sign in this source line.
    return local + "@" + "localhost"


def drive_line() -> str:
    # Sample: Build one doc line. The line names drive D and the plans folder.
    return "D" + ":\\" + "plans" + "\\x"


def git(repo: Path, args: list[str], env: dict[str, str]) -> None:
    # Sample: Commit one file. git status is empty.
    merged = os.environ.copy()
    merged.update(env)
    completed = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        env=merged,
        text=True,
        capture_output=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"git exit {completed.returncode}")


def identity(name: str, email: str) -> dict[str, str]:
    # Sample: The author and the committer are both "Old Person".
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }


def start_repo(folder: Path, env: dict[str, str]) -> None:
    # Sample: git init and a HEAD that names branch sample. The branch is "sample".
    folder.mkdir(parents=True, exist_ok=True)
    git(folder, ["init"], env)
    git(folder, ["symbolic-ref", "HEAD", "refs/heads/sample"], env)


def commit_file(repo: Path, relative: str, text: str, env: dict[str, str], message: str) -> None:
    # Sample: Write README and commit it. The log has one commit.
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, ["add", "-A"], env)
    git(
        repo,
        [
            "-c",
            f"user.name={env['GIT_AUTHOR_NAME']}",
            "-c",
            f"user.email={env['GIT_AUTHOR_EMAIL']}",
            "commit",
            "-m",
            message,
        ],
        env,
    )


def gate_args(
    source: Path, out: Path, report: Path, deny: Path, salt: Path, extra: list[str]
) -> list[str]:
    # Sample: Build the command list. It has no push flag.
    return [
        "--source",
        str(source),
        "--out",
        str(out),
        "--report",
        str(report),
        "--denylist",
        str(deny),
        "--salt-file",
        str(salt),
        *extra,
    ]


def outside(tmp: Path) -> tuple[Path, Path]:
    # Sample: Write a salt and an empty deny list next to the sample repo.
    salt = tmp / "salt.txt"
    deny = tmp / "deny.txt"
    salt.write_text("sample-salt", encoding="utf-8")
    deny.write_text("", encoding="utf-8")
    return deny, salt
