"""The export files the web viewer's readers are tested against (H9-1b).

``web/src/features/synthesis/fileFormats.test.ts`` reads ``tests/fixtures/viewer/``: the PRISMA flowcharts and a BibTeX
file. These tests write the same files with the real exporters and compare, so a change to what an
exporter writes fails here until the fixtures (and with them the viewer's tests) are brought up to
date: ``python tests/export/test_viewer_fixtures.py`` rewrites them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.models import PaperRecord
from literate.core.prisma import (
    FlowColumn,
    Identification,
    Inclusion,
    Prisma,
    Prisma2020,
    Screening,
    SourceCount,
    render_prisma,
)
from literate.export.citations import papers_to_bibtex

FIXTURES = Path(__file__).parent.parent / "fixtures" / "viewer"


def _simple() -> str:
    return render_prisma(
        Prisma(
            protocol_version=2,
            identification=Identification(
                records_from_databases=40,
                records_from_uploads=6,
                duplicates_removed=4,
                records_after_duplicates_removed=42,
                records_from_citation_searching=3,
            ),
            screening=Screening(
                screened=40,
                excluded=25,
                excluded_by_criterion={"E1": 20, "E2": 5},
                unsure=2,
                awaiting=5,
            ),
            inclusion=Inclusion(included=13, not_retrieved=1, with_answers=12),
        )
    )


def _prisma_2020() -> str:
    """Every optional box, and a person's text that needs each Mermaid escape."""
    return render_prisma(
        Prisma2020(
            protocol_version=3,
            sources=(
                SourceCount(
                    source='Scopus "core" & <more>', source_type="database", run_id="r1", records=30
                ),
                SourceCount(source="A website", source_type="website", run_id="r2", records=2),
            ),
            records_from_databases=30,
            records_from_other_sources=2,
            records_uploaded=5,
            records_from_citation_searching=4,
            duplicates_removed=3,
            databases_and_registers=FlowColumn(
                records_identified=30,
                awaiting_screening=2,
                records_screened=25,
                records_excluded=10,
                reports_sought=15,
                reports_not_retrieved=1,
                awaiting_assessment=1,
                reports_assessed=13,
                reports_excluded=4,
                reports_excluded_by_reason={"Not a trial": 3, "other": 1},
                reports_unsure=1,
                reports_included=8,
            ),
            other_methods=FlowColumn(
                records_identified=11,
                records_screened=11,
                records_excluded=5,
                reports_sought=6,
                reports_assessed=6,
                reports_excluded=2,
                reports_excluded_by_reason={"Wrong population": 2},
                reports_included=4,
            ),
            studies_included=11,
            reports_of_included_studies=12,
        )
    )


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


FILES = {"prisma.md": _simple, "prisma_2020.md": _prisma_2020, "references.bib": _references}


@pytest.mark.parametrize("name", sorted(FILES))
def test_viewer_fixture_is_what_the_exporter_writes(name: str) -> None:
    assert (FIXTURES / name).read_text(encoding="utf-8") == FILES[name]()


if __name__ == "__main__":
    for name, write in FILES.items():
        (FIXTURES / name).write_text(write(), encoding="utf-8")
