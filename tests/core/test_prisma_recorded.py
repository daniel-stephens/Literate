"""The flow diagram with searches run on the databases' own sites (#1056, the owner's rule of
2027-01-01): their recorded counts are the records identified, the uploads are the papers they
found, and the records not uploaded are excluded before upload."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from literate.core.flow import PAPERS_MERGED, ProjectFlow
from literate.core.models import Event, PaperRecord, SearchRun
from literate.core.prisma import prisma, prisma_2020, render_prisma
from literate.core.queryplan import QUERY_HELP_KIND, Concept, PlannedQuery, QueryPlan, plan_to_yaml
from tests.core.test_prisma_2020 import PROTOCOL
from tests.stages.test_filter import _to_filter

PAPERS = (
    *(PaperRecord(id=f"u-{n}", title=f"Uploaded {n}", found_via="upload") for n in range(3)),
    PaperRecord(id="s-0", title="From references", found_via="snowball"),
)


def _review(
    tmp_path: Path,
    review_type: str,
    recorded: tuple[int, ...] = (340, 60),
    imported: int = 0,
    matched_upload: bool = False,
) -> ProjectFlow:
    """Three uploads, one paper from citation searching, and a recorded search per number in
    ``recorded``. ``imported`` new papers come from a PubMed export imported as well; with
    ``matched_upload`` one more of its records matched the upload ``u-0``."""
    flow = ProjectFlow.create(tmp_path / review_type, "rec", "Recorded", review_type)
    papers = (
        *PAPERS,
        *(
            PaperRecord(id=f"d-{n}", title=f"Imported {n}", found_via="import:imp-1")
            for n in range(imported)
        ),
    )
    _to_filter(flow, PROTOCOL, start=False, papers=papers)
    if imported or matched_upload:
        run = SearchRun(
            run_id="imp-1",
            database="PubMed",
            query="llm",
            kind="import",
            source_type="database",
            records_in_file=imported + matched_upload,
        )
        flow.store.write_search_run(run)
        merged = {
            "import_run_id": "imp-1",
            "identified": imported + matched_upload,
            "duplicates": int(matched_upload),
            "added": imported,
            "merges": [["r-u", "u-0"]] if matched_upload else [],
        }
        flow.store.append("events", Event(kind=PAPERS_MERGED, data=merged))
    for n in range(3):
        flow.store.append("events", Event(kind="ingest.done", data={"paper_id": f"u-{n}"}))
    databases = ("scopus", "web_of_science")
    queries = tuple(
        PlannedQuery(database=db, query=f"Q{i}", retrieved=n, searched_on=date(2027, 1, 1))
        for i, (db, n) in enumerate(zip(databases, recorded, strict=False))
    )
    if queries:
        plan = QueryPlan(
            protocol_version=1, concepts=(Concept(name="x", terms=("x",)),), queries=queries
        )
        flow.store.write_version(QUERY_HELP_KIND, plan_to_yaml(plan))
    return flow


def test_prisma_2020_counts_recorded_searches_and_the_records_not_uploaded(
    tmp_path: Path,
) -> None:
    counts = prisma_2020(_review(tmp_path, "systematic").store)
    assert counts.records_from_recorded_searches == 400
    assert counts.excluded_before_upload == 397  # 400 retrieved, 3 uploaded
    assert counts.uploads_from_recorded_searches
    # the uploads are the searches' papers: the databases column; citation searching stays other
    assert counts.databases_and_registers.records_identified == 3
    assert counts.other_methods.records_identified == 1
    text = render_prisma(counts)
    assert "Databases (n = 400)" in text
    assert "Scopus: 340" in text and "Web of Science: 60" in text
    assert "Excluded before upload (screened on the database site) (n = 397)" in text
    assert "Uploads (n = 0)" in text
    assert "screened on the database site: they are the records excluded before upload" in text


def test_the_one_phase_flow_shows_the_recorded_searches_and_the_gap(tmp_path: Path) -> None:
    counts = prisma(_review(tmp_path, "scoping").store)
    assert counts.identification.excluded_before_upload == 397
    assert [r.records for r in counts.identification.recorded] == [340, 60]
    text = render_prisma(counts)
    assert "Records identified on the databases' own sites (n = 400)" in text
    assert "Excluded before upload, screened on the database site (n = 397)" in text
    assert "rec --> up" in text


def test_without_recorded_searches_the_flows_are_unchanged(tmp_path: Path) -> None:
    for review_type in ("systematic", "scoping"):
        store = _review(tmp_path, review_type, recorded=()).store
        text = render_prisma(prisma_2020(store) if review_type == "systematic" else prisma(store))
        assert "Excluded before upload" not in text and "own sites" not in text
    counts = prisma_2020(_review(tmp_path / "again", "systematic", recorded=()).store)
    assert counts.other_methods.records_identified == 4  # uploads stay under other methods
    assert counts.excluded_before_upload == 0


def test_more_uploads_than_records_recorded_is_never_a_negative_gap(tmp_path: Path) -> None:
    counts = prisma_2020(_review(tmp_path, "systematic", recorded=(1, 1)).store)
    assert counts.excluded_before_upload == 0


def test_the_other_exports_give_the_same_recorded_counts(tmp_path: Path) -> None:
    """#1058 R1-1, R1-2: the note, item 6, the Methods, the appendix and PRISMA-ScR agree."""
    from literate.core.synthesis import QuestionSynthesis, Synthesis, render_report
    from literate.export.checklist import prisma_scr_checklist
    from literate.export.prisma2020 import prisma_2020_checklist
    from literate.export.strategy import search_strategy, search_strategy_md

    store = _review(tmp_path, "systematic").store
    note = render_prisma(prisma_2020(store))
    assert "uploads that matched no imported record" not in note
    assert "Records identified by other methods (citation searching" in note
    item6 = {i.item: i for i in prisma_2020_checklist(store).items}["6"].recorded
    assert "Papers uploaded from the database searches: 3" in item6
    assert "excluded before upload (screened on the database site): 397" in item6
    assert "uploaded by hand" not in item6
    synthesis = Synthesis(
        overview="An overview.",
        questions=(QuestionSynthesis(question_id="Q1", summary="A summary."),),
    )
    said = "Searched on the databases' own sites: 400 records retrieved (Scopus 340; "
    assert said in render_report(synthesis, store, PROTOCOL)
    appendix = search_strategy_md(search_strategy(store))
    assert "| Retrieved on the databases' own sites (recorded) | 400 |" in appendix
    assert "| Excluded before upload (screened on the database site) | 397 |" in appendix
    scoping = _review(tmp_path / "s", "scoping").store
    selection = {i.number: i for i in prisma_scr_checklist(scoping).items}[14].recorded
    assert said in selection and "of which 397 were excluded before upload" in selection


def test_more_uploads_than_recorded_is_explained_under_the_diagram(tmp_path: Path) -> None:
    """#1058 R1-4: 3 uploaded, 2 recorded: the note says why nothing was excluded before upload."""
    text = render_prisma(prisma_2020(_review(tmp_path, "systematic", recorded=(1, 1)).store))
    assert "More papers were uploaded (3) than the recorded searches retrieved (2)" in text


def test_the_reported_identification_carries_the_prisma_2020_gap(tmp_path: Path) -> None:
    """#1058 R1-3, R2-2: the texts read the diagram's gap, not the one-phase count's, which
    differ once an import matched an upload."""
    from literate.core.prisma import reported_identification

    store = _review(tmp_path, "systematic", matched_upload=True).store
    gap = prisma_2020(store).excluded_before_upload
    assert (
        gap != prisma(store).identification.excluded_before_upload
    )  # the fixture tells them apart
    assert reported_identification(store).excluded_before_upload == gap


def test_an_import_of_another_database_does_not_count_as_uploads(tmp_path: Path) -> None:
    """#1058 R2-1: three recorded, three uploaded, five from another database's export: no note;
    two recorded: the note gives the three uploads, not the eight papers of the column."""
    even = render_prisma(prisma_2020(_review(tmp_path, "systematic", (3,), imported=5).store))
    assert "More papers were uploaded" not in even
    more = prisma_2020(_review(tmp_path / "more", "systematic", (2,), imported=5).store)
    text = render_prisma(more)
    assert "More papers were uploaded (3) than the recorded searches retrieved (2)" in text


def test_the_one_phase_flow_explains_more_uploads_than_recorded(tmp_path: Path) -> None:
    """#1058 R2-3: the scoping flow says it too."""
    text = render_prisma(prisma(_review(tmp_path, "scoping", recorded=(1, 1)).store))
    assert "More papers were uploaded (3) than the recorded searches retrieved (2)" in text
    plain = render_prisma(prisma(_review(tmp_path / "p", "scoping").store))
    assert "More papers were uploaded" not in plain
