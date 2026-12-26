"""The report headings the Synthesis page goes by match the report writer's (#418)."""

from __future__ import annotations

import re
from pathlib import Path

from literate.core import synthesis

PAGE = Path(__file__).parents[2] / "web" / "src" / "features" / "synthesis" / "reportHeadings.ts"


def _page_names() -> dict[str, str]:
    """The constants ``reportHeadings.ts`` exports, by name."""
    text = PAGE.read_text(encoding="utf-8")
    return dict(re.findall(r'export const (\w+) = "([^"]*)";', text))


def test_the_page_and_the_report_writer_name_the_same_headings() -> None:
    page = _page_names()
    assert page == {
        "METHODS_HEADING": synthesis.METHODS_HEADING,
        "OVERVIEW_HEADING": synthesis.OVERVIEW_HEADING,
        "REFERENCES_HEADING": synthesis.REFERENCES_HEADING,
        "EVIDENCE_HEADING": synthesis.EVIDENCE_HEADING,
    }


def test_the_report_writer_writes_those_headings() -> None:
    """The writer's own lines use the constants: no heading text is spelled a second time."""
    source = Path(synthesis.__file__).read_text(encoding="utf-8")
    for name in ("Methods", "Overview", "References", "Evidence"):
        assert f"## {name}" not in source, name  # in any form: a line, a search, a split
    for constant in (
        "METHODS_HEADING",
        "OVERVIEW_HEADING",
        "REFERENCES_HEADING",
        "EVIDENCE_HEADING",
    ):
        assert f"## {{{constant}}}" in source, constant
