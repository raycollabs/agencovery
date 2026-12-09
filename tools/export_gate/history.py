from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tools.export_gate.scans import FIXTURE_LIMIT, file_problem, refused


def git(
    args: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    # Sample: Run git status in an empty repo. The return code is 0.
    merged = os.environ.copy()
    merged["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        merged.update(env)
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=merged,
        text=True,
        capture_output=True,
        shell=False,
        check=False,
    )


def git_bytes(args: list[str], cwd: Path) -> bytes:
    # Sample: Show one committed file. Return its bytes.
    completed = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"git exit {completed.returncode}")
    return completed.stdout


def require_git(completed: subprocess.CompletedProcess[str], label: str) -> str:
    # Sample: A failed git status raises RuntimeError.
    if completed.returncode != 0:
        raise RuntimeError(f"{label} exit {completed.returncode}")
    return completed.stdout


def source_commits(source: Path, squash: bool) -> list[str]:
    # Sample: A repo with 2 commits returns 2 ids. Squash returns the last id.
    text = require_git(git(["rev-list", "--reverse", "HEAD"], source), "rev-list")
    commits = [line for line in text.splitlines() if line]
    if not commits:
        raise RuntimeError("source has no commit")
    if squash:
        return [commits[-1]]
    return commits


def list_files(source: Path, commit: str) -> list[str]:
    # Sample: List files at HEAD. Return the tracked paths.
    raw = git_bytes(["ls-tree", "-r", "-z", "--name-only", commit], source)
    return [item.decode("utf-8", "surrogateescape") for item in raw.split(b"\x00") if item]


def clear_worktree(out: Path) -> None:
    # Sample: Delete readme.md and keep .git.
    import shutil

    for child in out.iterdir():
        if child.name == ".git":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def author_env(name: str, email: str) -> dict[str, str]:
    # Sample: Set the author name to Export Gate. Both author and committer match.
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }


def replay(
    source: Path,
    out: Path,
    patterns: list[str],
    author_name: str,
    author_email: str,
    squash: bool,
) -> tuple[list[str], list[dict[str, object]]]:
    # Sample: Copy 2 commits. The new log has 2 commits and the named author.
    out.mkdir(parents=True, exist_ok=False)
    require_git(git(["init"], out), "init")
    require_git(git(["symbolic-ref", "HEAD", "refs/heads/export"], out), "branch")
    identity = author_env(author_name, author_email)
    copied: list[str] = []
    blocked: list[dict[str, object]] = []
    for commit in source_commits(source, squash):
        clear_worktree(out)
        for relative in list_files(source, commit):
            data = git_bytes(["show", f"{commit}:{relative}"], source)
            problem = file_problem(relative, data)
            posix = relative.replace("\\", "/")
            allowed_fixture = posix.startswith("tests/fixtures/") and len(data) < FIXTURE_LIMIT
            if refused(relative, patterns) and not (allowed_fixture and problem is None):
                if problem is not None:
                    blocked.append(
                        {
                            "scan": "file",
                            "source_commit": commit,
                            "path": relative,
                            "line": 0,
                            "detail": problem,
                        }
                    )
                continue
            if problem is not None:
                blocked.append(
                    {
                        "scan": "file",
                        "source_commit": commit,
                        "path": relative,
                        "line": 0,
                        "detail": problem,
                    }
                )
                continue
            target = out / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        require_git(git(["add", "-A"], out, identity), "add")
        message = "Export " + commit[:12]
        require_git(
            git(
                [
                    "-c",
                    f"user.name={author_name}",
                    "-c",
                    f"user.email={author_email}",
                    "commit",
                    "--allow-empty",
                    "-m",
                    message,
                ],
                out,
                identity,
            ),
            "commit",
        )
        copied.append(require_git(git(["rev-parse", "HEAD"], out), "rev-parse").strip())
    return copied, blocked
