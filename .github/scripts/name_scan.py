import hashlib
import hmac
import os
import re
import subprocess
import sys
from pathlib import Path

DENYLIST_VARIABLE = "AGENCOVERY_NAME_DENYLIST"
SALT_VARIABLE = "AGENCOVERY_NAME_SALT_FILE"
TOKEN = re.compile(r"[a-z0-9]+")
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
EMAIL_ALLOWED: frozenset[str] = frozenset()
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV4_ALLOWED = frozenset({"127.0.0.1", "0.0.0.0"})  # noqa: S104
PATH_PATTERNS = [
    ("windows-path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\")),
    ("windows-path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:/(?!/)")),
    ("posix-home-path", re.compile(r"(?<![\w.])/(home|Users|mnt/[a-z])/\w")),
    ("drive-path", re.compile(r"(?<![\w.:/])/[a-z]/[A-Za-z]\w*/")),
]


def load_denylist(path: Path) -> frozenset[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip())


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line and (root / line).is_file()]


SALT: bytes = b""


def denied_tokens(text: str, denylist: frozenset[str]) -> int:
    # Sample: Read "Ask acme for data" with the keyed hash of "acme" in the list. Return 1.
    count = 0
    for token in TOKEN.findall(text.lower()):
        if hmac.new(SALT, token.encode("utf-8"), hashlib.sha256).hexdigest() in denylist:
            count += 1
    return count


def line_findings(rel: str, number: int, line: str, denylist: frozenset[str]) -> list[str]:
    # Sample: Read a line with drive letter Q, a colon and a backslash. Return "windows-path".
    findings: list[str] = []
    if denied_tokens(line, denylist):
        findings.append(f"{rel}:{number}: private-name")
    for match in EMAIL.finditer(line):
        if match.group(0).lower() not in EMAIL_ALLOWED:
            findings.append(f"{rel}:{number}: email")
    for match in IPV4.finditer(line):
        if match.group(0) not in IPV4_ALLOWED:
            findings.append(f"{rel}:{number}: ip-address")
    for name, pattern in PATH_PATTERNS:
        if pattern.search(line):
            findings.append(f"{rel}:{number}: {name}")
    return findings


def scan(root: Path, files: list[str], denylist: frozenset[str]) -> list[str]:
    findings: list[str] = []
    for rel in files:
        if denied_tokens(rel, denylist):
            findings.append(f"{rel}: private-name in file path")
        data = (root / rel).read_bytes()
        if b"\x00" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            findings.extend(line_findings(rel, number, line, denylist))
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path.cwd()
    global SALT
    denylist: frozenset[str] = frozenset()
    list_path = os.environ.get(DENYLIST_VARIABLE)
    salt_path = os.environ.get(SALT_VARIABLE)
    if list_path and salt_path:
        denylist = load_denylist(Path(list_path))
        SALT = Path(salt_path).read_bytes()
    else:
        print("name-scan: no deny list configured, the private-name check is skipped")
    findings = scan(root, tracked_files(root), denylist)
    for finding in findings:
        print(finding)
    print(f"name-scan: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
