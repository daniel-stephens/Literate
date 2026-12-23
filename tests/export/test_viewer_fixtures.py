"""The export files the web viewer's readers are tested against (H9-1b).

``web/src/fileFormats.test.ts`` reads ``tests/fixtures/viewer/``: a BibTeX file. These tests write
the same files with the real exporters and compare, so a change to what an exporter writes fails
here until the fixtures (and with them the viewer's tests) are brought up to date:
``python tests/export/test_viewer_fixtures.py`` rewrites them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.models import PaperRecord
from literate.export.citations import papers_to_bibtex

FIXTURES = Path(__file__).parent.parent / "fixtures" / "viewer"


def _references() -> str:
    return papers_to_bibtex(
        [
            PaperRecord(
                id="p-1",
                title=(
                    "Costs & benefits of {braces}: 50% of $10 at #1, a_b, x^2, ~, "
                    "and a \\ backslash"
                ),
                authors=["Ada Lovelace", "Grace Hopper"],
                year=2021,
                venue="Journal of Tests",
                doi="10.1000/j_t.2021(3)",
                url="https://example.org/a?b=1&c=2",
                abstract="First line.\nSecond line, with a comma.",
            ),
            PaperRecord(
                id="p-2",
                title="A preprint",
                authors=["Alan Turing"],
                external_ids={"arxiv": "2101.00001"},
            ),
            PaperRecord(id="p-3", title=""),
        ]
    )


FILES = {"references.bib": _references}


@pytest.mark.parametrize("name", sorted(FILES))
def test_viewer_fixture_is_what_the_exporter_writes(name: str) -> None:
    assert (FIXTURES / name).read_text(encoding="utf-8") == FILES[name]()


if __name__ == "__main__":
    for name, write in FILES.items():
        (FIXTURES / name).write_text(write(), encoding="utf-8")
