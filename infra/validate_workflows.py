from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEX = set("0123456789abcdef")


def split_flow(text: str) -> list[str]:
    # Sample: Split "a, \"b,c\", d". Get three parts.
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for char in text:
        if quote:
            buf.append(char)
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
            buf.append(char)
            continue
        if char == ",":
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    parts.append("".join(buf))
    return parts


def parse_scalar(text: str) -> object:
    # Sample: Parse "[\"3.11\", \"3.12\"]". Get 3.11 and 3.12.
    value = text.strip()
    if value == "{}":
        return {}
    if value == "[]":
        return []
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [parse_scalar(part.strip()) for part in split_flow(inner)]
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    if value == "true":
        return True
    if value == "false":
        return False
    if value == "null":
        return None
    if value.isdigit():
        return int(value)
    return value


def bare_colon(text: str) -> bool:
    # Sample: Read "\"5432:5432\"". Return False.
    quote: str | None = None
    for char in text:
        if quote:
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
            continue
        if char == ":":
            return True
    return False


def split_key(text: str) -> tuple[str, str]:
    # Sample: Split "image: postgres:15". The key is image.
    quote: str | None = None
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
            continue
        if char == ":":
            return text[:index].strip(), text[index + 1 :].strip()
    raise ValueError(text)


def logical_lines(text: str) -> list[tuple[int, str]]:
    rows: list[tuple[int, str]] = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        rows.append((len(raw) - len(raw.lstrip(" ")), raw.strip()))
    return rows


def parse_block(lines: list[tuple[int, str]], index: int, indent: int) -> tuple[object, int]:
    if index >= len(lines) or lines[index][0] < indent:
        return None, index
    if lines[index][1].startswith("- "):
        return parse_list(lines, index, lines[index][0])
    return parse_map(lines, index, lines[index][0])


def take_map_keys(
    lines: list[tuple[int, str]], index: int, indent: int, node: dict[str, object]
) -> int:
    while index < len(lines) and lines[index][0] == indent and not lines[index][1].startswith("- "):
        key, rest = split_key(lines[index][1])
        index += 1
        if rest == "":
            nested, index = parse_block(lines, index, indent + 2)
            node[key] = nested
        else:
            node[key] = parse_scalar(rest)
    return index


def parse_map(
    lines: list[tuple[int, str]], index: int, indent: int
) -> tuple[dict[str, object], int]:
    node: dict[str, object] = {}
    index = take_map_keys(lines, index, indent, node)
    return node, index


def parse_list(lines: list[tuple[int, str]], index: int, indent: int) -> tuple[list[object], int]:
    items: list[object] = []
    while index < len(lines) and lines[index][0] == indent and lines[index][1].startswith("- "):
        content = lines[index][1][2:]
        if bare_colon(content):
            key, rest = split_key(content)
            node: dict[str, object] = {}
            index += 1
            if rest == "":
                nested, index = parse_block(lines, index, indent + 2)
                node[key] = nested
            else:
                node[key] = parse_scalar(rest)
            index = take_map_keys(lines, index, indent + 2, node)
            items.append(node)
        else:
            items.append(parse_scalar(content))
            index += 1
    return items, index


def load_yaml(text: str) -> object:
    # Sample: Load "name: ci". Get a map with key name.
    value, index = parse_block(logical_lines(text), 0, 0)
    if index != len(logical_lines(text)) and value is None:
        raise ValueError("empty workflow")
    return value


def check_pin(uses: str, label: str, errors: list[str]) -> None:
    pin = uses.rsplit("@", 1)[-1] if "@" in uses else ""
    if len(pin) != 40 or any(char not in HEX for char in pin):
        errors.append(f"{label}: action pin is not a 40-character SHA")


def check_job_shape(data: object, label: str) -> list[str]:
    # Sample: A job with runs-on and one run step has no error.
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        return [f"{label}: jobs map is missing"]
    jobs = data["jobs"]
    if not isinstance(jobs, dict):
        return [f"{label}: jobs map is missing"]
    for name, job in jobs.items():
        if not isinstance(job, dict) or "runs-on" not in job:
            errors.append(f"{label}: {name} has no runs-on")
            continue
        steps = job.get("steps")
        if not isinstance(steps, list) or not steps:
            errors.append(f"{label}: {name} has no steps")
            continue
        for number, step in enumerate(steps, start=1):
            if not isinstance(step, dict) or ("run" not in step and "uses" not in step):
                errors.append(f"{label}: {name} step {number} has no run or uses")
                continue
            if "uses" in step:
                check_pin(str(step["uses"]), f"{label}: {name} step {number}", errors)
    return errors


def matrix_lines(data: object) -> tuple[list[str], list[str]]:
    if not isinstance(data, dict):
        return [], []
    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not isinstance(jobs.get("tests"), dict):
        return [], []
    tests = jobs["tests"]
    if not isinstance(tests, dict):
        return [], []
    strategy = tests.get("strategy")
    if not isinstance(strategy, dict) or not isinstance(strategy.get("matrix"), dict):
        return [], []
    matrix = strategy["matrix"]
    if not isinstance(matrix, dict):
        return [], []
    versions = matrix.get("python-version", [])
    systems = matrix.get("os", [])
    version_list = [str(item) for item in versions] if isinstance(versions, list) else []
    system_list = [str(item) for item in systems] if isinstance(systems, list) else []
    return version_list, system_list


def display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.name


def main(argv: list[str]) -> int:
    # Sample: Run on ci.yml. The report lists 3.11, 3.12, 3.13, ubuntu-latest and windows-latest.
    if len(argv) > 1:
        paths = [Path(argv[1])]
    else:
        paths = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    errors: list[str] = []
    for path in paths:
        data = load_yaml(path.read_text(encoding="utf-8"))
        shown = display_path(path)
        errors.extend(check_job_shape(data, shown))
        print(f"workflow: {shown}")
        if path.name == "ci.yml":
            versions, systems = matrix_lines(data)
            print("python-version: " + " ".join(versions))
            print("os: " + " ".join(systems))
            if versions != ["3.11", "3.12", "3.13"]:
                errors.append("ci.yml python matrix is not 3.11 3.12 3.13")
            if systems != ["ubuntu-latest", "windows-latest"]:
                errors.append("ci.yml os matrix is not ubuntu-latest windows-latest")
    print(f"errors: {len(errors)}")
    for item in errors:
        print(item)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
