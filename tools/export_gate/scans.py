from __future__ import annotations

import fnmatch
import hashlib
import hmac
import re
import tomllib
from importlib.metadata import distributions
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).resolve().parent
FAKE_PREFIX = "FAKE-"
HASH_PREFIX_LEN = 12
ARCHIVE_SUFFIXES = {".zip", ".tar", ".gz", ".tgz", ".7z"}
DATABASE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
FIXTURE_LIMIT = 64 * 1024

VALUE_PATTERNS = [
    ("api-key-sk", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}")),
    ("slack-token", re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("google-api-key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
]
ASSIGNMENT = re.compile(
    r"(?i)(api[_-]?key|secret|token|passw(or)?d)\w*[\"']?\s*[:=]\s*[\"']([^\"'\s]{12,})[\"']"
)
TOKEN = re.compile(r"[a-z0-9]+")
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV4_ALLOWED = frozenset({"127.0.0.1", "0.0.0." + "0"})


def windows_patterns() -> list[re.Pattern[str]]:
    # Sample: Build the drive pattern. It matches a letter, a colon and a backslash.
    colon = ":"
    back = "\\"
    slash = "/"
    first = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]" + colon + re.escape(back))
    second = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]" + colon + slash + r"(?!/)")
    return [first, second]


def posix_pattern() -> re.Pattern[str]:
    # Sample: Build the home pattern. It matches a slash, home, and a slash.
    home = "/" + "home" + "/"
    users = "/" + "Users" + "/"
    mount = "/" + "mnt" + "/"
    body = "(?<![\\w.])(?:" + home + "|" + users + "|" + mount + "[a-z]/)\\w"
    return re.compile(body)


def load_lines(path: Path) -> list[str]:
    # Sample: Read a file with one blank line and "MIT". Return ["MIT"].
    if not path.is_file():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def refused(relative: str, patterns: list[str]) -> bool:
    # Sample: Match private/keys.txt against private/. Return True.
    posix = relative.replace("\\", "/")
    name = posix.rsplit("/", 1)[-1]
    for pattern in patterns:
        if pattern.endswith("/"):
            prefix = pattern[:-1]
            if posix == prefix or posix.startswith(prefix + "/"):
                return True
            continue
        if any(fnmatch.fnmatch(candidate, pattern) for candidate in (posix, name)):
            return True
    return False


def is_fake(line: str, start: int) -> bool:
    # Sample: Read 'FAKE-sk-' before a match at sk-. Return True.
    if line[max(0, start - len(FAKE_PREFIX)) : start] == FAKE_PREFIX:
        return True
    return line[start:].startswith(FAKE_PREFIX)


def secret_findings(relative: str, text: str) -> list[tuple[int, str]]:
    # Sample: Read key = "FAKE-sk-" plus 20 letters. Return no finding.
    found: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for name, pattern in VALUE_PATTERNS:
            for match in pattern.finditer(line):
                if not is_fake(line, match.start()):
                    found.append((number, name))
        for match in ASSIGNMENT.finditer(line):
            if not is_fake(line, match.start(3)):
                found.append((number, "assignment"))
    return found


def token_digest(salt: bytes, token: str) -> str:
    # Sample: Hash the token "sample". Return 64 hex characters.
    return hmac.new(salt, token.encode("utf-8"), hashlib.sha256).hexdigest()


def name_findings(
    relative: str, text: str, denylist: frozenset[str], salt: bytes
) -> list[tuple[int, str]]:
    # Sample: A line holds one denied token. Return the 12-character hash prefix.
    found: list[tuple[int, str]] = []
    windows = windows_patterns()
    posix = posix_pattern()
    for number, line in enumerate(text.splitlines(), start=1):
        for token in TOKEN.findall(line.lower()):
            digest = token_digest(salt, token)
            if digest in denylist:
                found.append((number, "hash-prefix " + digest[:HASH_PREFIX_LEN]))
        for _match in EMAIL.finditer(line):
            found.append((number, "email"))
        for match in IPV4.finditer(line):
            if match.group(0) not in IPV4_ALLOWED:
                found.append((number, "ip-address"))
        for pattern in windows:
            if pattern.search(line):
                found.append((number, "windows-path"))
                break
        if posix.search(line):
            found.append((number, "posix-path"))
    return found


def file_problem(relative: str, data: bytes) -> str | None:
    # Sample: A 10-byte zip under tests/fixtures/ returns None.
    posix = relative.replace("\\", "/")
    small_fixture = posix.startswith("tests/fixtures/") and len(data) < FIXTURE_LIMIT
    suffix = Path(posix).suffix.lower()
    if suffix in ARCHIVE_SUFFIXES:
        return None if small_fixture else "archive"
    if suffix in DATABASE_SUFFIXES:
        return None if small_fixture else "database"
    if b"\x00" in data[:8192] and not small_fixture:
        return "binary"
    return None


def dependency_names(root: Path) -> list[str]:
    # Sample: Read dependencies = ["psycopg>=3"]. Return ["psycopg"].
    names: list[str] = []
    project = root / "pyproject.toml"
    if project.is_file():
        data = tomllib.loads(project.read_text(encoding="utf-8"))
        project_table = data.get("project", {})
        if isinstance(project_table, dict):
            raw = list(project_table.get("dependencies", []))
            extras = project_table.get("optional-dependencies", {})
            if isinstance(extras, dict):
                for values in extras.values():
                    raw.extend(values)
            for item in raw:
                names.append(re.split(r"[<>=;\[]", str(item), maxsplit=1)[0].strip())
    for lock_name in ("requirements-dev.lock", "infra/requirements-dev.lock"):
        lock = root / lock_name
        if not lock.is_file():
            continue
        for line in lock.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("--"):
                continue
            if "==" in stripped:
                names.append(stripped.split("==", 1)[0].strip().rstrip("\\").strip())
    return [name for name in names if name]


def licence_of(name: str) -> str:
    # Sample: An installed MIT package returns MIT.
    wanted = name.lower().replace("_", "-")
    for dist in distributions():
        meta: Any = dist.metadata
        dist_name = str(meta.get("Name", "")).lower().replace("_", "-")
        if dist_name != wanted:
            continue
        expression = str(meta.get("License-Expression", "") or meta.get("License", "") or "")
        lines = expression.splitlines()
        return lines[0].strip() if lines else ""
    return ""


def load_exceptions(path: Path) -> list[tuple[str, str]]:
    # Sample: Read "psycopg LGPL-3.0-only optional-extra". Return that pair.
    # Sample: Read "packaging Apache-2.0_OR_BSD-2-Clause dev". The licence has spaces. Return it.
    rows: list[tuple[str, str]] = []
    for line in load_lines(path):
        parts = line.split()
        if len(parts) >= 2:
            rows.append((parts[0].lower().replace("_", "-"), parts[1].replace("_", " ")))
    return rows


def licence_rows(
    names: list[str], exceptions: list[tuple[str, str]], permitted: set[str]
) -> list[dict[str, str]]:
    # Sample: psycopg with LGPL-3.0-only and no exception returns NEEDS_APPROVAL.
    rows: list[dict[str, str]] = []
    for name in names:
        licence = licence_of(name) or "UNKNOWN"
        key = name.lower().replace("_", "-")
        approved = any(
            item_name == key and (item_licence == "*" or item_licence == licence)
            for item_name, item_licence in exceptions
        )
        status = "OK" if licence in permitted or approved else "NEEDS_APPROVAL"
        rows.append({"name": name, "licence": licence, "status": status})
    return rows


def canonical_digest(body: dict[str, object]) -> str:
    # Sample: Digest {"ok": 1}. Return 64 hex characters.
    import json

    payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
