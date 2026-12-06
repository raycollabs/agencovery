from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("docs/concepts.md", "docs/stores.md", "docs/threat-model.md")
SYMBOL = re.compile(r"`([a-z_][a-z_.]*):([A-Za-z_][A-Za-z0-9_]*)`")
TEST = re.compile(r"`(test_[a-z0-9_]+)`")
UPPER = re.compile(r"`([A-Z][A-Z0-9_]{3,})`")


def check_symbols(text: str) -> list[str]:
    # Sample: A page cites `store.memory:NoSuchThing`. The result holds that citation.
    missing: list[str] = []
    for module, name in SYMBOL.findall(text):
        try:
            loaded = importlib.import_module("agencovery." + module)
        except ImportError:
            missing.append(f"{module}:{name}")
            continue
        if not hasattr(loaded, name):
            missing.append(f"{module}:{name}")
    return missing


def check_tests(text: str) -> list[str]:
    # Sample: A page cites `test_no_such_test`. The result holds that name.
    sources = [*(ROOT / "tests").rglob("*.py"), *(ROOT / "src" / "agencovery").rglob("*.py")]
    body = "\n".join(path.read_text(encoding="utf-8") for path in sources)
    return [name for name in TEST.findall(text) if f"def {name}(" not in body]


def check_codes(text: str) -> list[str]:
    # Sample: A page cites `BAD_ARGUMENT`. It is an error code. `NO_SUCH_CODE` is reported.
    from agencovery.model import errors, states, types

    known: set[str] = set()
    for enum in (errors.ErrorCode, states.RunState, types.EffectClass, types.EffectState):
        known.update(item.name for item in enum)
    known.update(item.name for item in types.Reservation)
    return [name for name in UPPER.findall(text) if name not in known and name != "RESERVED"]


def main() -> int:
    # Sample: Check three pages. Print one line for each finding. Return 1 on a finding.
    findings: list[str] = []
    for page in PAGES:
        text = (ROOT / page).read_text(encoding="utf-8")
        findings += [f"{page} symbol {item}" for item in check_symbols(text)]
        findings += [f"{page} test {item}" for item in check_tests(text)]
        findings += [f"{page} code {item}" for item in check_codes(text)]
    for line in findings:
        print(line)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
