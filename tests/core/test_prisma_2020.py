"""The PRISMA 2020 two-phase flow of a systematic review (issue H8-7, #387).

Built on fixture stores that write the record shapes of the contract (#381) directly: decisions at
``filter`` and ``filter.fulltext``, ``Retrieval`` and ``Study`` records, and
``SearchRun(kind="import")``; no other track's code is used. Duplicates of imports reach the flow
through ``identification()`` once H8-2 (#382) makes it read ``import_run_id``.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from literate.core.flow import PAPERS_MERGED, ProjectFlow
from literate.core.models import Decision, Event, PaperRecord, Retrieval, SearchRun, Study
from literate.core.prisma import (
    FlowColumn,
    Prisma,
    Prisma2020,
    prisma,
    prisma_2020,
    prisma_flow,
    render_prisma,
)
from literate.core.protocol import Criterion, Protocol, Question
from literate.export.prisma2020 import prisma_2020_checklist
from literate.export.report import export_all
from literate.ingest.imports import SearchDetails, import_export
from literate.ingest.upload import upload_files
from tests.ingest.pdfgen import make_pdf
from tests.ingest.test_upload import _to_upload
from tests.stages.test_filter import HUMAN, _to_filter

PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(Question(id="Q1", text="Which benchmark?"),),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    exclusion=(Criterion(id="E1", text="Not in English"), Criterion(id="E2", text="No data")),
)
PAPERS = (
    *(PaperRecord(id=f"d-{n}", title=f"Imported {n}", found_via="import:imp-1") for n in range(7)),
    PaperRecord(id="u-0", title="Uploaded 0", found_via="upload"),
    PaperRecord(id="u-1", title="From references", found_via="snowball"),
    PaperRecord(id="u-2", title="Uploaded 2", found_via="upload"),
)


def _decide(
    flow: ProjectFlow, paper: str, stage: str, decision: str, criterion: str = "I1"
) -> None:
    flow.store.append(
        "decisions",
        Decision(
            paper_id=paper,
            stage=stage,
            decision=decision,  # type: ignore[arg-type]
            criterion=criterion,
            reason="fixture",
            confidence=1.0,
            by=HUMAN,
            protocol_version=1,
        ),
    )


def _retrieval(flow: ProjectFlow, paper: str, status: str) -> None:
    flow.store.append(
        "retrievals",
        Retrieval(paper_id=paper, status=status, reason="fixture", by=HUMAN),  # type: ignore[arg-type]
    )


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """Ten papers of a systematic review, screened in both phases.

    Databases and registers: d-0 include/include; d-1 unsure/include (one study with d-0); d-2
    excluded at title/abstract; d-3 not retrieved (its full-text decision does not count); d-4
    excluded at full text for E2 and E1 (E1 first in protocol order); d-5 excluded for ``other``;
    d-6 not screened yet. Other methods: u-0 uploaded and included; u-1 from citation searching,
    excluded; u-2 uploaded, sought and not assessed yet.
    """
    flow = ProjectFlow.create(tmp_path, "sr", "Systematic demo", "systematic")
    _to_filter(flow, PROTOCOL, start=False, papers=PAPERS)
    store = flow.store
    for run_id, source, kind, n in (
        ("imp-1", "Scopus", "database", 7),
        ("imp-2", "CT.gov", "register", 2),
    ):
        store.write_search_run(
            SearchRun(
                run_id=run_id,
                database=source,
                query="llm",
                kind="import",
                source_type=kind,
                records_in_file=n,
            )  # type: ignore[arg-type]
        )
    # an earlier connector search whose plan file is gone: its counts come from the merge event
    merged = {"plan_version": 1, "identified": 3, "duplicates": 2, "added": 1}
    store.append("events", Event(kind=PAPERS_MERGED, data=merged))
    for paper, decision in (
        ("d-0", "include"),
        ("d-1", "unsure"),
        ("d-2", "exclude"),
        ("d-3", "include"),
        ("d-4", "include"),
        ("d-5", "include"),
        ("u-0", "include"),
        ("u-1", "exclude"),
        ("u-2", "unsure"),
    ):
        _decide(flow, paper, "filter", decision, "E1" if decision == "exclude" else "I1")
    for paper, decision, criterion in (
        ("d-0", "include", "I1"),
        ("d-1", "include", "I1"),
        ("d-3", "include", "I1"),
        ("d-4", "exclude", "E2,E1"),
        ("d-5", "exclude", "other"),
        ("u-0", "include", "I1"),
    ):
        _decide(flow, paper, "filter.fulltext", decision, criterion)
    _retrieval(flow, "d-0", "not_retrieved")
    _retrieval(flow, "d-0", "retrieved")  # the newest record wins
    _retrieval(flow, "d-3", "not_retrieved")
    store.append(
        "studies", Study(study_id="S1", report_ids=["d-0", "d-1"], primary_report="d-0", by=HUMAN)
    )
    return flow


def _arithmetic(c: FlowColumn) -> None:
    assert c.records_identified - c.awaiting_screening == c.records_screened
    assert c.records_screened - c.records_excluded == c.reports_sought
    assert c.reports_sought - c.reports_not_retrieved - c.awaiting_assessment == c.reports_assessed
    assert c.reports_assessed - c.reports_excluded - c.reports_unsure == c.reports_included
    assert sum(c.reports_excluded_by_reason.values()) == c.reports_excluded


def test_the_two_phase_counts(flow: ProjectFlow) -> None:
    counts = prisma_2020(flow.store)
    main, other = counts.databases_and_registers, counts.other_methods
    assert main == FlowColumn(
        records_identified=7, awaiting_screening=1, records_screened=6, records_excluded=1,
        reports_sought=5, reports_not_retrieved=1, reports_assessed=4, reports_excluded=2,
        reports_excluded_by_reason={"E1": 1, "other": 1}, reports_included=2,
    )  # fmt: skip
    assert other == FlowColumn(
        records_identified=3, records_screened=3, records_excluded=1, reports_sought=2,
        awaiting_assessment=1, reports_assessed=1, reports_included=1,
    )  # fmt: skip
    _arithmetic(main)
    _arithmetic(other)


def test_the_arithmetic_holds_when_screening_is_complete(flow: ProjectFlow) -> None:
    _decide(flow, "d-6", "filter", "exclude", "E1")
    _decide(flow, "u-2", "filter.fulltext", "exclude", "E2")
    counts = prisma_2020(flow.store)
    for c in (counts.databases_and_registers, counts.other_methods):
        assert c.awaiting_screening == c.awaiting_assessment == c.reports_unsure == 0
        assert c.records_screened - c.records_excluded == c.reports_sought
        assert c.reports_sought - c.reports_not_retrieved == c.reports_assessed
        assert c.reports_assessed - c.reports_excluded == c.reports_included
    assert counts.other_methods.reports_excluded_by_reason == {"E2": 1}


def test_identification_and_studies(flow: ProjectFlow) -> None:
    counts = prisma_2020(flow.store)
    assert counts.records_from_databases == 7 + 3 and counts.records_from_registers == 2
    assert [(s.source, s.source_type, s.records) for s in counts.sources] == [
        ("Scopus", "database", 7),
        ("CT.gov", "register", 2),
    ]
    assert counts.duplicates_removed == 2
    assert counts.records_uploaded == 2 and counts.records_from_other_sources == 0
    # three included reports (d-0, d-1, u-0) of two studies: S1 holds d-0 and d-1
    included = (
        counts.databases_and_registers.reports_included + counts.other_methods.reports_included
    )
    assert counts.reports_of_included_studies == included == 3
    assert counts.studies_included == 2 and counts.included_study_ids == ("S1", "u-0")


def test_a_still_unsure_report_is_not_included_unless_linked_to_an_included_study(
    flow: ProjectFlow,
) -> None:
    _decide(flow, "u-0", "filter.fulltext", "unsure")
    other = prisma_2020(flow.store).other_methods
    assert other.reports_unsure == 1 and other.reports_included == 0
    _arithmetic(other)
    # a person's unsure on a report of an included study (d-1 of S1) leaves it an included
    # report, as the full-text counts say: only a person's exclusion outranks the link (H9-2)
    _decide(flow, "d-1", "filter.fulltext", "unsure")
    main = prisma_2020(flow.store).databases_and_registers
    assert main.reports_unsure == 0 and main.reports_included == 2
    _arithmetic(main)


def test_the_diagram_draws_prisma_2020(flow: ProjectFlow) -> None:
    counts = prisma_2020(flow.store)
    diagram = render_prisma(counts)
    assert diagram.startswith("# PRISMA 2020 flow\n") and "```mermaid\nflowchart TD" in diagram
    assert "subgraph dr [Identification of studies via databases and registers]" in diagram
    assert "subgraph om [Identification of studies via other methods]" in diagram
    assert 'dr_nr["Reports not retrieved (n = 1)"]' in diagram
    assert 'dr_rx["Reports excluded (n = 2)<br/>E1: 1<br/>other: 1"]' in diagram
    assert 'dr_ass["Reports assessed for eligibility (n = 4)"]' in diagram
    assert 'om_wa["Awaiting assessment (n = 1)"]' in diagram
    assert "Studies included in review (n = 2)<br/>Reports of included studies (n = 3)" in diagram
    # not retrieved comes before assessment, not after inclusion (H4-4's one-phase drawing)
    assert "dr_sought --> dr_nr" in diagram and "inc --> " not in diagram
    assert re.findall(r"n = (\d+)", diagram) and render_prisma(prisma_2020(flow.store)) == diagram


def test_export_writes_the_2020_flow_for_a_systematic_review(flow: ProjectFlow) -> None:
    files, counts = export_all(flow.store)
    assert isinstance(counts, Prisma2020) and "prisma.json" in files
    data = json.loads(flow.store.read_report_artifact("prisma.json"))
    assert data == counts.model_dump(mode="json") and data["checklist"] == "PRISMA 2020"
    assert flow.store.read_report_artifact("prisma.md") == render_prisma(counts)


def test_a_scoping_review_keeps_its_flow(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "sc", "Scoping demo", "scoping")
    _to_filter(flow, PROTOCOL, start=False, papers=PAPERS)
    _decide(flow, "d-0", "filter", "include")
    counts = prisma_flow(flow.store)
    assert isinstance(counts, Prisma) and counts == prisma(flow.store)
    assert render_prisma(counts).startswith("# PRISMA flow\n")


def test_the_cli_summary_adds_both_columns(flow: ProjectFlow) -> None:
    from literate.cli import _prisma_2020_line

    line = _prisma_2020_line(prisma_2020(flow.store))
    assert "records screened: 9; excluded: 2" in line
    assert "reports sought: 7; not retrieved: 1; assessed: 5; excluded: 2 (E1: 1, other: 1)" in line
    assert line.endswith("included: 2 studies in 3 reports")


def test_a_website_import_is_another_method_and_names_are_escaped(flow: ProjectFlow) -> None:
    store = flow.store
    store.write_search_run(
        SearchRun(
            run_id="imp-3",
            database='The "AI" index',
            query="llm",
            kind="import",
            source_type="website",
            records_in_file=4,
        )
    )
    store.write_paper(PaperRecord(id="w-0", title="From a website", found_via="import:imp-3"))
    _decide(flow, "w-0", "filter", "include")
    _decide(flow, "w-0", "filter.fulltext", "exclude", ",")  # no id: the reason is "other"
    counts = prisma_2020(flow.store)
    assert counts.records_from_other_sources == 4 and counts.records_from_databases == 7 + 3
    assert counts.other_methods.records_identified == 4  # u-0, u-1, u-2 and w-0
    assert counts.other_methods.reports_excluded_by_reason == {"other": 1}
    assert counts.records_uploaded == 2
    diagram = render_prisma(counts)
    assert "The #quot;AI#quot; index: 4" in diagram and '"AI"' not in diagram
    (om,) = [line for line in diagram.splitlines() if line.startswith("    id_om[")]
    (db,) = [line for line in diagram.splitlines() if line.startswith("    id_db[")]
    assert "The #quot;AI#quot; index: 4" in om and "AI" not in db


def test_an_upload_an_import_matched_counts_as_that_search(tmp_path: Path) -> None:
    """#430 (B8): a PDF uploaded before the export that also holds it was found by that search,
    and the flow's boxes still add up."""
    flow = ProjectFlow.create(tmp_path, "sr", "Systematic demo", "systematic")
    _to_upload(flow)
    store = flow.store
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    (pdfs / "ellery.pdf").write_bytes(
        make_pdf([["Screening Prioritisation for Systematic Reviews",
                   "https://doi.org/10.5555/JRA.2021.0101", "Abstract", "Text."]])
    )  # fmt: skip
    (pdfs / "own.pdf").write_bytes(
        make_pdf([["A Paper No Database Returned", "Abstract", "Text."]])
    )
    upload_files(flow, [pdfs / "ellery.pdf", pdfs / "own.pdf"], by=HUMAN)
    exports = Path(__file__).parents[1] / "fixtures" / "exports"
    details = SearchDetails(source="Scopus", query="llm", searched_on=date(2026, 12, 1))
    report = import_export(
        flow, "scopus.ris", (exports / "scopus.ris").read_bytes(), details, by=HUMAN
    )
    assert report.duplicates == 1  # the upload's record
    upload = next(p for p in store.list_papers() if store.read_paper(p).file == "ellery.pdf")
    assert store.read_paper(upload).found_via == "upload"  # the record was merged into it
    counts = prisma_2020(store)
    assert counts.records_uploaded == 1  # own.pdf only
    assert counts.duplicates_removed == 0  # the matched record is the paper, not a duplicate
    main, other = counts.databases_and_registers, counts.other_methods
    assert main.records_identified == report.records_in_file == report.added + 1
    assert other.records_identified == 1
    identified = (
        counts.records_from_databases
        + counts.records_from_registers
        + counts.records_from_other_sources
        + counts.records_uploaded
        + counts.records_from_citation_searching
    )
    assert (
        identified - counts.duplicates_removed == main.records_identified + other.records_identified
    )
    assert len(store.list_papers()) == main.records_identified + other.records_identified
    item6 = next(i for i in prisma_2020_checklist(store).items if i.item == "6")
    assert "matched no search: 1." in item6.recorded
