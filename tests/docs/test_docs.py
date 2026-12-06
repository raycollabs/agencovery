from __future__ import annotations

import re
from pathlib import Path

from tools.docs_check import PAGES, ROOT, check_codes, check_symbols, check_tests


def pages() -> dict[str, str]:
    # Sample: Read the three pages. The result has three keys.
    return {page: (ROOT / page).read_text(encoding="utf-8") for page in PAGES}


class DocsCite:
    def test_each_cited_symbol_exists(self) -> None:
        # Sample: Read docs/stores.md. `store.memory:MemoryStore` imports. No finding.
        for page, text in pages().items():
            assert check_symbols(text) == [], page

    def test_missing_symbol_is_reported(self) -> None:
        # Sample: A text cites `store.memory:NoSuchThing`. The check gives one finding.
        assert check_symbols("see `store.memory:NoSuchThing`") == ["store.memory:NoSuchThing"]

    def test_each_cited_test_exists(self) -> None:
        # Sample: A text cites `test_no_such_test`. The check gives one finding.
        assert check_tests("see `test_no_such_test`") == ["test_no_such_test"]
        for page, text in pages().items():
            assert check_tests(text) == [], page


class DocsCodes:
    def test_each_error_code_in_pages_is_in_errors(self) -> None:
        # Sample: `NO_SUCH_CODE` is reported. `BAD_ARGUMENT` is not.
        assert check_codes("`NO_SUCH_CODE` `BAD_ARGUMENT`") == ["NO_SUCH_CODE"]
        for page, text in pages().items():
            assert check_codes(text) == [], page


class DocsTerms:
    def test_no_effect_kind_label(self) -> None:
        # Sample: No page has the text "effect.kind".
        for page, text in pages().items():
            assert "effect.kind" not in text, page

    def test_planned_section_holds_postgres_and_sqlite(self) -> None:
        # Sample: In docs/stores.md the words PostgreSQL and SQLite follow the Planned heading.
        text = pages()["docs/stores.md"]
        head, _, planned = text.partition("## Planned (not in the code)")
        assert "PostgreSQL" not in head
        assert "SQLite" not in head
        assert "PostgreSQL" in planned
        assert "SQLite" in planned


class DocsLint:
    def test_no_marketing_words(self) -> None:
        # Sample: No page has the words better, faster, best or first.
        pattern = re.compile(r"\b(better|faster|best|first)\b", re.IGNORECASE)
        for page, text in pages().items():
            assert pattern.search(text) is None, page


def test_module_exists() -> None:
    # Sample: tools/docs_check.py exists next to the pages.
    assert Path(ROOT / "tools" / "docs_check.py").is_file()
