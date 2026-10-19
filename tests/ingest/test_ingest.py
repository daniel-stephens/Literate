"""PDF ingestion with page maps and heuristic metadata (issue H2-1a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.models import PageText
from literate.core.store import ProjectStore, UnknownRecordError
from literate.ingest.ingest import (
    INGEST_DONE,
    INGEST_DUPLICATE,
    INGEST_FAILED,
    IngestError,
    ingest_file,
    paper_id_for,
)
from literate.ingest.metadata import MAX_ABSTRACT, extract_metadata
from literate.ingest.pdf import NoTextError, PdfReadError, extract_pages
from tests.ingest.pdfgen import make_pdf

PAPER = [
    [
        "arXiv:2403.01234v2 [cs.CL] 5 Mar 2024",
        "Evaluating Long-Context Reasoning in Large",
        "Language Models",
        "Ann Author, Bob Writer",
        "University of Somewhere",
        "Abstract",
        "We evaluate how well large language models reason over long docu-",
        "ments. Our benchmark covers narratives and reports.",
        "1 Introduction",
        "Long documents are hard.",
    ],
    [],
    ["Results are on page three. DOI: https://doi.org/10.1234/abc.567."],
]


def _pages(*texts: str) -> list[PageText]:
    return [PageText(page=n, text=t) for n, t in enumerate(texts, start=1)]


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


# ---- extraction ----------------------------------------------------------------------------------


def test_extract_pages_keeps_numbers_and_empty_pages() -> None:
    extraction = extract_pages(make_pdf(PAPER))
    assert [p.page for p in extraction.pages] == [1, 2, 3]
    assert extraction.pages[0].text.startswith("arXiv:2403.01234v2")
    assert "long docu-\nments" in extraction.pages[0].text  # left as extracted
    assert extraction.pages[1].text == ""
    assert "page three" in extraction.pages[2].text
    assert extraction.warnings == []


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"hello, not a pdf", "not a PDF"),
        (b"%PDF-1.4\n garbage with no objects", "cannot read the PDF"),
    ],
)
def test_unreadable_files(data: bytes, message: str) -> None:
    with pytest.raises(PdfReadError, match=message):
        extract_pages(data)


def test_encrypted(monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("PDF requires a password")

    monkeypatch.setattr("literate.ingest.pdf.pdfplumber.open", locked)
    with pytest.raises(PdfReadError, match="password-protected or encrypted"):
        extract_pages(make_pdf(PAPER))


class PDFPasswordIncorrect(Exception):  # noqa: N818 -- named like pdfminer's, no message
    pass


def test_encrypted_by_exception_class(monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(*args: Any, **kwargs: Any) -> Any:
        try:
            raise PDFPasswordIncorrect()
        except PDFPasswordIncorrect as inner:
            raise RuntimeError("wrapped") from inner

    monkeypatch.setattr("literate.ingest.pdf.pdfplumber.open", locked)
    with pytest.raises(PdfReadError, match="password-protected or encrypted"):
        extract_pages(make_pdf(PAPER))


def test_no_text() -> None:
    with pytest.raises(NoTextError, match="no text on any of 2 pages"):
        extract_pages(make_pdf([[], []]))


def test_a_failing_page_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfplumber.page import Page

    real = Page.extract_text

    def flaky(self: Page, *args: Any, **kwargs: Any) -> str:
        if self.page_number == 2:
            raise ValueError("bad font")
        return str(real(self, *args, **kwargs))

    monkeypatch.setattr(Page, "extract_text", flaky)
    extraction = extract_pages(make_pdf([["one"], ["two"], ["three"]]))
    assert [p.text for p in extraction.pages] == ["one", "", "three"]
    assert extraction.warnings == ["page 2: ValueError: bad font"]


# ---- metadata ------------------------------------------------------------------------------------


def test_metadata_from_a_paper() -> None:
    meta = extract_metadata(extract_pages(make_pdf(PAPER)).pages)
    assert meta.title == "Evaluating Long-Context Reasoning in Large Language Models"
    assert meta.abstract == (
        "We evaluate how well large language models reason over long documents. "
        "Our benchmark covers narratives and reports."
    )
    assert meta.arxiv_id == "2403.01234" and meta.year == 2024
    assert meta.doi is None  # only the first two pages are searched


def test_metadata_variants() -> None:
    meta = extract_metadata(
        _pages(
            "Proceedings of Something 2021\nA Short Title About Models\n"
            "Abstract: Inline abstract text here.\nKeywords: x",
            "doi:10.1145/3442188.3445922, more",
        )
    )
    assert meta.title == "A Short Title About Models"
    assert meta.abstract == "Inline abstract text here."
    assert meta.doi == "10.1145/3442188.3445922"
    assert meta.year == 2021 and meta.arxiv_id is None


def test_abstract_after_a_dash() -> None:
    meta = extract_metadata(
        _pages("A Paper With A Title\nAbstract\u2014We test dashes.\n1. Introduction")
    )
    assert meta.abstract == "We test dashes."


@pytest.mark.parametrize(
    "first_page",
    [
        "x\nAbstract\nWe evaluate how well models reason over text.",
        "Short\nAnn Author, Bob Writer\nAbstract\nWe evaluate how well models reason.",
        "Short\nAnn Author and Bob Writer\nAbstract: We evaluate models.",
    ],
)
def test_no_title_is_better_than_an_invented_one(first_page: str) -> None:
    assert extract_metadata(_pages(first_page)).title is None


def test_venue_words_inside_a_title() -> None:
    meta = extract_metadata(
        _pages(
            "Journal of Things, Vol. 3\nNeural Volume Rendering of Scenes\nAnn Author, Bob Writer"
        )
    )
    assert meta.title == "Neural Volume Rendering of Scenes"


def test_metadata_missing() -> None:
    meta = extract_metadata(_pages("x\n12\nAbstract\n"))
    assert meta == type(meta)()  # nothing invented
    assert extract_metadata([]).title is None


def test_abstract_is_capped() -> None:
    meta = extract_metadata(_pages("A Paper With A Title\nAbstract\n" + "word " * 2000))
    assert meta.abstract is not None and len(meta.abstract) == MAX_ABSTRACT


def test_future_years_are_ignored() -> None:
    meta = extract_metadata(_pages("A Paper With A Title\nSee 2999 and 2019."))
    assert meta.year == 2019


# ---- ingest_file ---------------------------------------------------------------------------------


def test_ingest_file(store: ProjectStore) -> None:
    data = make_pdf(PAPER)
    store.add_file("long-context.pdf", data)
    result = ingest_file(store, "long-context.pdf")
    paper = result.paper
    assert paper.id == paper_id_for(data) and paper.id.startswith("p-") and len(paper.id) == 14
    assert not result.duplicate
    assert paper.title == "Evaluating Long-Context Reasoning in Large Language Models"
    assert paper.source == "upload" and paper.found_via == "upload"
    assert paper.file == "long-context.pdf" and paper.page_count == 3
    assert paper.external_ids == {"arxiv": "2403.01234"} and paper.year == 2024
    assert paper.text_path == f"text/{paper.id}.pages.json"
    assert store.read_paper(paper.id) == paper
    assert [p.page for p in store.read_pages(paper.id)] == [1, 2, 3]
    (event,) = store.read("events")
    assert event.kind == INGEST_DONE and event.stage == "gather.upload"
    assert event.data["paper_id"] == paper.id and event.data["pages"] == 3
    assert event.data["title_found"] is True and event.data["warnings"] == []


def test_same_bytes_twice_is_one_paper(store: ProjectStore) -> None:
    data = make_pdf(PAPER)
    store.add_file("a.pdf", data)
    store.add_file("copy of a.pdf", data)
    first = ingest_file(store, "a.pdf")
    second = ingest_file(store, "copy of a.pdf")
    assert second.duplicate and second.paper == first.paper
    assert store.list_papers() == [first.paper.id]
    assert [e.kind for e in store.read("events")] == [INGEST_DONE, INGEST_DUPLICATE]


def test_title_falls_back_to_the_file_name(store: ProjectStore) -> None:
    store.add_file("notes 2024.pdf", make_pdf([["x"]]))
    paper = ingest_file(store, "notes 2024.pdf").paper
    assert paper.title == "notes 2024"
    assert store.read("events")[-1].data["title_found"] is False


@pytest.mark.parametrize(
    ("data", "error"),
    [(b"not a pdf", "PdfReadError"), (make_pdf([[]]), "NoTextError")],
)
def test_failure_writes_no_paper(store: ProjectStore, data: bytes, error: str) -> None:
    store.add_file("bad.pdf", data)
    with pytest.raises(IngestError, match=error):
        ingest_file(store, "bad.pdf")
    assert store.list_papers() == []
    (event,) = store.read("events")
    assert event.kind == INGEST_FAILED and event.data["error"].startswith(error)


def test_unknown_file(store: ProjectStore) -> None:
    with pytest.raises(UnknownRecordError):
        ingest_file(store, "missing.pdf")


def test_failure_after_extraction_is_recorded(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.add_file("a.pdf", make_pdf(PAPER))

    def broken(record: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_paper", broken)
    with pytest.raises(IngestError, match="OSError: disk full"):
        ingest_file(store, "a.pdf")
    assert store.list_papers() == []
    (event,) = store.read("events")
    assert event.kind == INGEST_FAILED and event.data["pages_written"] is True
    assert event.data["error"] == "OSError: disk full"


def test_title_starting_with_abstract() -> None:
    meta = extract_metadata(
        _pages(
            "Abstract Meaning Representation for Sembanking\nAnn Author, Bob Writer\n"
            "Abstract\nWe describe a semantic bank.\n1 Introduction"
        )
    )
    assert meta.title == "Abstract Meaning Representation for Sembanking"
    assert meta.abstract == "We describe a semantic bank."


def test_title_case_title_with_and_is_not_an_author_list() -> None:
    meta = extract_metadata(
        _pages("Graph Neural Networks and Transformers\nUniversity of X, Department of Y")
    )
    assert meta.title == "Graph Neural Networks and Transformers"
