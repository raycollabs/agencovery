import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

HASH_ALLOWED = re.compile(r"^#(!| Sample: \S| type: ignore| noqa| pragma: )")
SQL_ALLOWED = re.compile(r"^-- Sample: \S")
HASH_SUFFIXES = {".toml", ".yml", ".yaml", ".cfg", ".ini", ".sh"}


def tracked_files(root: Path) -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [root / line for line in out.splitlines() if line and (root / line).is_file()]


def python_findings(path: Path, text: str) -> list[str]:
    # Sample: Read "x = 1  # This is needed for retries". Return one finding for line 1.
    findings: list[str] = []
    tokens = tokenize.generate_tokens(io.StringIO(text).readline)
    for tok in tokens:
        if tok.type == tokenize.COMMENT and not HASH_ALLOWED.match(tok.string):
            findings.append(f"{path}:{tok.start[0]}: {tok.string.strip()[:80]}")
    return findings


def sql_findings(path: Path, text: str) -> list[str]:
    # Sample: Read "SELECT 1; -- Sample: Return 1." Return no finding.
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        outside = line.split("'")[0::2]
        joined = "'".join(outside)
        index = joined.find("--")
        if index >= 0 and not SQL_ALLOWED.match(joined[index:]):
            findings.append(f"{path}:{number}: {joined[index:].strip()[:80]}")
        if "/*" in joined:
            findings.append(f"{path}:{number}: block comment")
    return findings


def hash_line_findings(path: Path, text: str) -> list[str]:
    # Sample: Read "# build settings" in ci.yml. Return one finding.
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("#") and not HASH_ALLOWED.match(stripped):
            findings.append(f"{path}:{number}: {stripped[:80]}")
    return findings


def scan(root: Path, files: list[Path]) -> list[str]:
    findings: list[str] = []
    for path in files:
        rel = path.relative_to(root)
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".py":
            findings.extend(python_findings(rel, text))
        elif path.suffix == ".sql":
            findings.extend(sql_findings(rel, text))
        elif path.suffix in HASH_SUFFIXES:
            findings.extend(hash_line_findings(rel, text))
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path.cwd()
    findings = scan(root, tracked_files(root))
    for finding in findings:
        print(finding)
    print(f"comment-lint: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
