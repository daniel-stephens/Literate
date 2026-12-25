"""Importing a database export as a reproducible search record (H8-2, #382)."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path

import pytest

from literate.core.flow import PAPERS_MERGED, ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.prisma import identification
from literate.ingest.imports import (
    ImportRefusedError,
    SearchDetails,
    import_export,
    imported_runs,
)
from literate.ingest.ingest import INGEST_ATTACHED, INGEST_DONE
from literate.ingest.upload import UploadError, upload_files
from tests.ingest.pdfgen import make_pdf
from tests.ingest.test_upload import HUMAN, _to_upload

FIXTURES = Path(__file__).parents[1] / "fixtures" / "exports"
SCOPUS = SearchDetails(
    source="Scopus",
    query='TITLE-ABS-KEY("systematic review" AND screening AND automat*)',
    searched_on=date(2026, 12, 1),
    limits="2019-2023; English",
    filters="Document type: Article, Conference Paper",
)
WOS = SearchDetails(
    source="Web of Science Core Collection",
    platform="Clarivate",
    query='TS=("systematic review" AND screening AND automat*)',
    searched_on=date(2026, 12, 2),
)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    project = ProjectFlow.create(tmp_path / "projects", "demo", "Demo", "scoping")
    _to_upload(project)
    return project


def _import(flow: ProjectFlow, name: str, details: SearchDetails = SCOPUS):  # type: ignore[no-untyped-def]
    return import_export(flow, name, (FIXTURES / name).read_bytes(), details, by=HUMAN)


def _snapshot(flow: ProjectFlow) -> tuple[object, ...]:
    store = flow.store
    return (
        store.read("events"),
        store.list_files(),
        store.list_papers(),
        store.list_search_runs(),
    )


def test_an_import_is_one_search_run_with_every_field(flow: ProjectFlow) -> None:
    report = _import(flow, "scopus.ris")
    data = (FIXTURES / "scopus.ris").read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    assert report.run_id == f"import-{sha[:12]}"
    run = flow.store.read_search_run(report.run_id)
    assert run.kind == "import" and run.database == "Scopus" and run.query == SCOPUS.query
    assert (run.file, run.file_sha256, run.searched_on) == ("scopus.ris", sha, date(2026, 12, 1))
    assert (run.limits, run.filters, run.platform) == (SCOPUS.limits, SCOPUS.filters, None)
    assert (run.source_type, run.records_in_file, run.hits, run.by) == ("database", 4, 4, HUMAN)
    assert run.records[0].title.startswith("Screening Prioritisation")
    assert flow.store.read_file("scopus.ris") == data
    papers = [flow.store.read_paper(i) for i in flow.store.list_papers()]
    assert {p.found_via for p in papers} == {f"import:{report.run_id}"}
    assert {p.source for p in papers} == {"Scopus"}
    assert (report.added, report.duplicates, report.library_size) == (4, 0, 4)
    assert report.submitted and flow.machine.status == "awaiting_review"
    assert [r.run_id for r in imported_runs(flow.store)[0]] == [report.run_id]


def test_two_overlapping_exports_are_counted_from_the_log(flow: ProjectFlow) -> None:
    scopus = _import(flow, "scopus.ris")
    wos = _import(flow, "wos.ris", WOS)  # 2 records also in Scopus, 1 repeated within the file
    assert (wos.records_in_file, wos.duplicates, wos.within_file_duplicates, wos.added) == (
        4,
        3,
        1,
        1,
    )
    merged = [e for e in flow.store.read("events") if e.kind == PAPERS_MERGED]
    assert [e.data["import_run_id"] for e in merged] == [scopus.run_id, wos.run_id]
    ident = identification(flow.store)
    assert ident.records_from_databases == 8  # the sum of both files
    assert ident.duplicates_removed == 3  # the overlap (2) and the duplicate within a file (1)
    assert ident.records_after_duplicates_removed == 5 == len(flow.store.list_papers())
    assert [(d.database, d.records) for d in ident.databases] == [
        ("Scopus", 4),
        ("Web of Science Core Collection", 4),
    ]


def test_the_source_type_is_recorded(flow: ProjectFlow) -> None:
    _import(flow, "acm.bib", SCOPUS.model_copy(update={"source": "ACM DL"}))
    website = _import(
        flow,
        "ieee.csv",
        SCOPUS.model_copy(update={"source": "A lab website", "source_type": "website"}),
    )
    assert flow.store.read_search_run(website.run_id).source_type == "website"
    assert (website.duplicates, website.added) == (1, 1)  # the testbed paper is in both


@pytest.mark.parametrize(
    ("update", "reason"),
    [
        ({"source": "  "}, "name the source"),
        ({"query": ""}, "give the query"),
        ({"searched_on": "tomorrow"}, "in the future"),
    ],
)
def test_an_import_without_source_query_or_a_real_date_is_refused(
    flow: ProjectFlow, update: dict[str, object], reason: str
) -> None:
    if update.get("searched_on") == "tomorrow":  # at run time: Django may change the process TZ
        update = {"searched_on": date.today() + timedelta(days=1)}
    before = _snapshot(flow)
    with pytest.raises(ImportRefusedError, match=reason):
        _import(flow, "scopus.ris", SCOPUS.model_copy(update=update))
    assert _snapshot(flow) == before


def test_a_date_is_required() -> None:
    with pytest.raises(ValueError, match="searched_on"):
        SearchDetails(source="Scopus", query="x")  # type: ignore[call-arg]


def test_a_malformed_file_is_refused_and_writes_nothing(flow: ProjectFlow) -> None:
    before = _snapshot(flow)
    with pytest.raises(ImportRefusedError, match=r"bad\.ris: record 1 is not closed"):
        import_export(flow, "bad.ris", b"TY  - JOUR\nTI  - A\n", SCOPUS, by=HUMAN)
    with pytest.raises(ImportRefusedError, match="no title column"):
        import_export(flow, "bad.csv", b"Name,Year\nx,2020\n", SCOPUS, by=HUMAN)
    with pytest.raises(UploadError):
        import_export(flow, "../x.ris", b"TY  - JOUR\nTI  - A\nER  -\n", SCOPUS, by=HUMAN)
    with pytest.raises(ApprovalError):
        import_export(flow, "x.ris", b"TY  - JOUR\nTI  - A\nER  -\n", SCOPUS, by="agent")
    assert _snapshot(flow) == before


def test_the_same_file_is_imported_once(flow: ProjectFlow) -> None:
    _import(flow, "scopus.ris")
    before = _snapshot(flow)
    data = (FIXTURES / "scopus.ris").read_bytes()
    with pytest.raises(ImportRefusedError, match="already imported"):
        import_export(flow, "again.ris", data, SCOPUS, by=HUMAN)
    assert _snapshot(flow) == before


def test_imports_are_allowed_only_at_gather_upload(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path / "projects", "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="imported at gather.upload"):
        _import(flow, "scopus.ris")
    assert flow.store.list_files() == [] and flow.store.list_search_runs() == []


def _pdf(tmp_path: Path, name: str, lines: list[str]) -> Path:
    path = tmp_path / "pdfs" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(make_pdf([lines]))
    return path


def test_a_pdf_uploaded_later_attaches_to_its_imported_record(
    flow: ProjectFlow, tmp_path: Path
) -> None:
    report = _import(flow, "scopus.ris")
    papers = {flow.store.read_paper(i).doi: i for i in flow.store.list_papers()}
    target = papers["10.5555/jra.2021.0101"]
    by_doi = _pdf(
        tmp_path,
        "ellery.pdf",
        [
            "Screening Prioritisation for Systematic Reviews",
            "Rowan Ellery, Imogen Tarrant",
            "https://doi.org/10.5555/JRA.2021.0101",
            "Abstract",
            "Text.",
        ],
    )
    by_title = _pdf(
        tmp_path,
        "tarrant.pdf",
        [
            "Reporting Search Strategies in Software Engineering Reviews",
            "Imogen Tarrant, Example University",
            "Abstract",
            "Text.",
        ],
    )
    unmatched = _pdf(
        tmp_path, "other.pdf", ["A Paper No Database Returned", "Ann Author", "Abstract", "Text."]
    )
    upload = upload_files(flow, [by_doi, by_title, unmatched], by=HUMAN)
    assert [i.paper_id for i in upload.items][:2] == [target, papers["10.5555/eml.2022.0011"]]
    assert upload.library_size == 5  # 4 imported + 1 unmatched upload
    paper = flow.store.read_paper(target)
    assert paper.file == "ellery.pdf" and paper.page_count == 1
    assert paper.text_path == f"text/{target}.pages.json"
    assert paper.title.startswith("Screening Prioritisation")  # the database's metadata stays
    assert flow.store.read_pages(target)[0].text.startswith("Screening Prioritisation")
    attached = [e for e in flow.store.read("events") if e.kind == INGEST_ATTACHED]
    assert [e.data["import_run_id"] for e in attached] == [report.run_id, report.run_id]
    assert [e.data["file"] for e in flow.store.read("events") if e.kind == INGEST_DONE] == [
        "other.pdf"
    ]
    ident = identification(flow.store)
    assert ident.records_from_uploads == 1  # the unmatched upload: PRISMA's other methods
    assert ident.records_from_databases == 4
    assert ident.records_after_duplicates_removed == 5
    # the same bytes again are a duplicate of the record that holds them
    again = upload_files(flow, [by_doi], by=HUMAN)
    assert again.items[0].duplicate and again.items[0].paper_id == target


def test_a_pdf_with_another_doi_does_not_attach_by_title(flow: ProjectFlow, tmp_path: Path) -> None:
    _import(flow, "scopus.ris")
    preprint = _pdf(
        tmp_path,
        "preprint.pdf",
        [
            "Reporting Search Strategies in Software Engineering Reviews",
            "Imogen Tarrant, Example University",
            "https://doi.org/10.5555/preprint.0001",
            "Abstract",
            "Text.",
        ],
    )
    (item,) = upload_files(flow, [preprint], by=HUMAN).items
    assert item.ok and item.paper_id
    assert flow.store.read_paper(item.paper_id).found_via == "upload"
    papers = [flow.store.read_paper(i) for i in flow.store.list_papers()]
    (imported,) = [p for p in papers if p.doi == "10.5555/eml.2022.0011"]
    assert imported.text_path is None


def test_a_failed_merge_is_recorded_and_a_retry_counts_cleanly(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = flow.store
    real = type(store).write_paper
    calls = {"n": 0}

    def flaky(self, record):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disk full")
        real(self, record)

    monkeypatch.setattr(type(store), "write_paper", flaky)
    with pytest.raises(OSError, match="disk full"):
        _import(flow, "scopus.ris")
    (failed,) = [e for e in store.read("events") if e.kind == "papers.failed"]
    assert len(failed.data["written"]) == 2
    monkeypatch.setattr(type(store), "write_paper", real)
    report = _import(flow, "scopus.ris")  # the same file again: the merge never succeeded
    assert (report.added, report.duplicates) == (4, 0)
    ident = identification(store)
    assert (ident.records_from_databases, ident.duplicates_removed) == (4, 0)
    assert ident.records_after_duplicates_removed == 4 == len(store.list_papers())


def test_a_batch_of_pdfs_reads_the_library_once_and_keeps_its_index_current(
    flow: ProjectFlow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#397: the papers are read once for the batch, not once per PDF, and a record a PDF of the
    batch attached to is not offered to the next PDF."""
    _import(flow, "scopus.ris")
    papers = {flow.store.read_paper(i).doi: i for i in flow.store.list_papers()}
    target = papers["10.5555/eml.2022.0011"]
    title = "Reporting Search Strategies in Software Engineering Reviews"
    authors = "Imogen Tarrant, Example University"
    first = _pdf(tmp_path, "one.pdf", [title, authors, "Abstract", "Text one."])
    second = _pdf(tmp_path, "two.pdf", [title, authors, "Abstract", "Text two."])
    other = _pdf(tmp_path, "other.pdf", ["A Paper No Database Returned", "Ann", "Abstract", "T."])
    same = tmp_path / "pdfs" / "one-again.pdf"  # the first one's bytes under another name
    same.write_bytes(first.read_bytes())
    store_type = type(flow.store)
    real = store_type.read_paper
    reads: list[str] = []

    def counted(self: object, paper_id: str):  # type: ignore[no-untyped-def]
        reads.append(paper_id)
        return real(self, paper_id)  # type: ignore[arg-type]

    monkeypatch.setattr(store_type, "read_paper", counted)
    upload = upload_files(flow, [first, second, other, same], by=HUMAN)
    monkeypatch.undo()
    by_file = {i.file: i for i in upload.items}
    # the four imported records once, the matched one again before it is written, and the
    # holder of the repeated bytes for the report; before: up to twice four for each PDF
    assert len(reads) == 6 and reads.count(target) == 3
    # the first PDF took the record; the second, with the same title, is a paper of its own
    assert by_file["one.pdf"].paper_id == target
    assert by_file["two.pdf"].ok and by_file["two.pdf"].paper_id not in papers.values()
    assert flow.store.read_paper(target).file == "one.pdf"
    # the same bytes within the batch: the index learned who holds them
    assert by_file["one-again.pdf"].duplicate and by_file["one-again.pdf"].paper_id == target
    assert upload.library_size == 6


def test_a_match_is_written_on_the_record_as_it_is_now(flow: ProjectFlow, tmp_path: Path) -> None:
    """#397: the index finds the record; what is written is built on a fresh read, so a change
    made after the index was read is kept, and a record that got a PDF meanwhile is not taken."""
    from literate.ingest.ingest import Library, ingest_file

    _import(flow, "scopus.ris")
    papers = {flow.store.read_paper(i).doi: i for i in flow.store.list_papers()}
    target = papers["10.5555/eml.2022.0011"]
    title = "Reporting Search Strategies in Software Engineering Reviews"
    lines = [title, "Imogen Tarrant, Example University", "Abstract", "Text."]
    library = Library(flow.store)
    assert library.match(None, title, None) is not None  # the index is read now
    before = flow.store.read_paper(target)
    flow.store.write_paper(before.model_copy(update={"abstract": "Added by another command."}))
    flow.store.add_file("one.pdf", _pdf(tmp_path, "one.pdf", lines).read_bytes())
    attached = ingest_file(flow.store, "one.pdf", library=library).paper
    assert attached.id == target and attached.abstract == "Added by another command."
    # another command gives a second record its PDF after the index was read: it is not taken
    doi = "10.5555/jra.2021.0101"
    stale = Library(flow.store)
    assert stale.match(doi, None, None) is not None
    taken = flow.store.read_paper(papers[doi])
    flow.store.write_paper(taken.model_copy(update={"text_path": "text/elsewhere.pages.json"}))
    late = [
        "Screening Prioritisation for Systematic Reviews",
        "R. Ellery",
        f"https://doi.org/{doi}",
    ]
    flow.store.add_file(
        "late.pdf", _pdf(tmp_path, "late.pdf", [*late, "Abstract", "T."]).read_bytes()
    )
    own = ingest_file(flow.store, "late.pdf", library=stale).paper
    assert own.id != papers[doi]
    assert flow.store.read_paper(papers[doi]).text_path == "text/elsewhere.pages.json"


def test_a_record_that_cannot_be_read_fails_every_ingest_job_of_the_batch(
    flow: ProjectFlow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#397: the index is read inside the jobs, so the failure is recorded per file; and a failed
    read leaves no partial index, so a later PDF of the batch fails too and does not become a
    second paper for a record it would have matched."""
    _import(flow, "scopus.ris")
    ids = sorted(flow.store.list_papers())
    by_doi = {flow.store.read_paper(i).doi: i for i in ids}
    target = by_doi["10.5555/eml.2022.0011"]
    bad = (
        next(i for i in ids if i != target and ids.index(i) < ids.index(target))
        if (ids.index(target) > 0)
        else None
    )
    if bad is None:  # the target sorts first: break the record after it and upload it second
        bad = ids[1]
    other = _pdf(tmp_path, "a-other.pdf", ["A Paper No Database Returned", "Ann", "Abstract", "T."])
    match = _pdf(
        tmp_path,
        "b-match.pdf",
        [
            "Reporting Search Strategies in Software Engineering Reviews",
            "Imogen Tarrant, Example University",
            "Abstract",
            "Text.",
        ],
    )
    store_type = type(flow.store)
    real = store_type.read_paper

    def broken(self: object, paper_id: str):  # type: ignore[no-untyped-def]
        if paper_id == bad:
            raise RuntimeError(f"{paper_id} cannot be read")
        return real(self, paper_id)  # type: ignore[arg-type]

    monkeypatch.setattr(store_type, "read_paper", broken)
    upload = upload_files(flow, [other, match], by=HUMAN)
    monkeypatch.undo()
    assert [i.ok for i in upload.items] == [False, False]
    assert all("cannot be read" in (i.error or "") for i in upload.items)
    assert sorted(flow.store.list_papers()) == ids  # no paper added, none doubled
    assert flow.store.read_paper(target).text_path is None
    failed = [e for e in flow.store.read("events") if e.kind == "job.failed"]
    assert len(failed) == 2
