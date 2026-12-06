import re
import subprocess
import sys
from pathlib import Path

FAKE_PREFIX = "FAKE-"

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

KEY_FILE_NAMES = [
    re.compile(r"(^|/)\.env(\.[^/]*)?$"),
    re.compile(r"\.(pem|key|p12|pfx|jks)$"),
    re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$"),
    re.compile(r"(^|/)set-[^/]*-key\.(cmd|bat|ps1|sh)$"),
    re.compile(r"(^|/)private/"),
    re.compile(r"(^|/)credentials\.json$"),
]


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line and (root / line).is_file()]


def is_fake(line: str, start: int) -> bool:
    # Sample: Read 'key = "FAKE-sk-abc..."' with a match at "sk-". Return True.
    return line[max(0, start - len(FAKE_PREFIX)) : start] == FAKE_PREFIX or line[start:].startswith(
        FAKE_PREFIX
    )


def line_findings(rel: str, number: int, line: str) -> list[str]:
    # Sample: Read 'token = "FAKE-abcdefghijklm"'. Return no finding.
    findings: list[str] = []
    for name, pattern in VALUE_PATTERNS:
        for match in pattern.finditer(line):
            if not is_fake(line, match.start()):
                findings.append(f"{rel}:{number}: {name}")
    for match in ASSIGNMENT.finditer(line):
        if not is_fake(line, match.start(3)):
            findings.append(f"{rel}:{number}: assignment")
    return findings


def scan(root: Path, files: list[str]) -> list[str]:
    findings: list[str] = []
    for rel in files:
        if any(p.search(rel) for p in KEY_FILE_NAMES):
            findings.append(f"{rel}: key-file-name")
            continue
        data = (root / rel).read_bytes()
        if b"\x00" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            findings.extend(line_findings(rel, number, line))
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path.cwd()
    findings = scan(root, tracked_files(root))
    for finding in findings:
        print(finding)
    print(f"secret-scan: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
