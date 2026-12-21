"""PDF ingestion with page maps and heuristic metadata (issue H2-1a)."""

from __future__ import annotations

import io
import random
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
from literate.ingest.pdf import NoTextError, PdfReadError, extract_pages, find_gutter
from tests.ingest.pdfgen import Placed, make_pdf, make_placed_pdf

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

    real = Page.extract_words

    def flaky(self: Page, *args: Any, **kwargs: Any) -> Any:
        if self.page_number == 2:
            raise ValueError("bad font")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Page, "extract_words", flaky)
    extraction = extract_pages(make_pdf([["one"], ["two"], ["three"]]))
    assert [p.text for p in extraction.pages] == ["one", "", "three"]
    assert extraction.warnings == ["page 2: ValueError: bad font"]


# ---- words and columns (H6-3) -------------------------------------------------------------------


def _column(x: float, top: float, tag: str, rows: int = 10) -> list[Placed]:
    """``rows`` lines of six words at ``x``, from ``top`` down, words tagged like ``L3w2``."""
    return [(x, top - 14 * i, " ".join(f"{tag}{i}w{j}" for j in range(6))) for i in range(rows)]


def _lines_of(tag: str, rows: int = 10) -> list[str]:
    return [" ".join(f"{tag}{i}w{j}" for j in range(6)) for i in range(rows)]


def test_words_set_apart_by_kerning_are_separate_words() -> None:
    import pdfplumber

    data = make_placed_pdf([[(72, 700, "Of|the|39|plausible|and|available|benchmarks")]])
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        assert pdf.pages[0].extract_text() == "Ofthe39plausibleandavailablebenchmarks"  # the bug
    page = extract_pages(data).pages[0]
    assert page.text == "Of the 39 plausible and available benchmarks"


def test_a_two_column_page_is_read_column_by_column() -> None:
    title: Placed = (150, 750, "A Benchmark Title That Runs Across The Whole Page Width")
    page = [title, *_column(72, 700, "L"), *_column(320, 700, "R")]
    text = extract_pages(make_placed_pdf([page])).pages[0].text
    assert text.split("\n") == [title[2], *_lines_of("L"), *_lines_of("R")]


def test_a_full_width_line_between_column_blocks_stays_between_them() -> None:
    caption: Placed = (120, 540, "Figure 1: a caption set across both of the columns of the page")
    page = [
        *_column(72, 700, "A", rows=8),
        *_column(320, 700, "B", rows=8),
        caption,
        *_column(72, 500, "C", rows=8),
        *_column(320, 500, "D", rows=8),
    ]
    text = extract_pages(make_placed_pdf([page])).pages[0].text
    expected = [*_lines_of("A", 8), *_lines_of("B", 8), caption[2], *_lines_of("C", 8)]
    assert text.split("\n") == [*expected, *_lines_of("D", 8)]


def test_a_single_column_page_is_not_split() -> None:
    rng = random.Random(3)
    vocabulary = ["a", "of", "the", "model", "reasoning", "long", "documents", "evaluated", "x"]
    lines = []
    for _ in range(30):
        words: list[str] = []
        while sum(len(w) + 1 for w in words) < 80:  # about 450 pt of Helvetica 11
            words.append(rng.choice(vocabulary))
        lines.append(" ".join(words))
    placed: list[Placed] = [(72, 740 - 16 * i, line) for i, line in enumerate(lines)]
    text = extract_pages(make_placed_pdf([placed])).pages[0].text
    assert text.split("\n") == lines


def test_a_page_whose_box_does_not_start_at_zero_finds_its_gutter() -> None:
    shift = 300
    title: Placed = (150 + shift, 750, "A Benchmark Title That Runs Across The Whole Page Width")
    page = [title, *_column(72 + shift, 700, "L"), *_column(320 + shift, 700, "R")]
    text = extract_pages(make_placed_pdf([page], left=shift)).pages[0].text
    assert text.split("\n") == [title[2], *_lines_of("L"), *_lines_of("R")]


def test_a_single_column_page_with_short_lines_and_gaps_is_not_split() -> None:
    # 10 short lines (headings, paragraph ends) stop before 40% of the width and 4 table-like rows
    # leave a wide gap mid-page, so only 16 of 30 lines (0.53) cross the emptiest middle strip:
    # above the 0.4 limit, so the page stays one column. A limit above 0.53 would split it and
    # move the rows' right halves after the left column.
    rng = random.Random(5)
    vocabulary = ["a", "of", "the", "model", "reasoning", "long", "documents", "evaluated", "x"]

    def words_to(chars: int) -> str:
        words: list[str] = []
        while sum(len(w) + 1 for w in words) < chars:
            words.append(rng.choice(vocabulary))
        return " ".join(words)

    placed: list[Placed] = []
    expected = []
    for i in range(30):
        y = 740 - 16 * i
        if i % 3 == 0:
            line = words_to(25)  # about 140 pt
            placed.append((72, y, line))
        elif i in (2, 8, 14, 20):
            left, right = words_to(30), words_to(30)  # a row with a gap in the middle
            placed += [(72, y, left), (340, y, right)]
            line = f"{left} {right}"
        else:
            line = words_to(80)  # about 450 pt
            placed.append((72, y, line))
        expected.append(line)
    text = extract_pages(make_placed_pdf([placed])).pages[0].text
    assert text.split("\n") == expected


def test_rotated_text_inside_the_body_comes_after_it() -> None:
    title = "A|Benchmark|Title|For|Long|Documents"
    body = [(72, 720, title), *_column(72, 690, "B", rows=4)]
    label = (200, 520, "Accuracy|of|the|model", True)  # a turned figure axis label
    page = extract_pages(make_placed_pdf([body], turned=[[label]])).pages[0]
    lines = page.text.split("\n")
    assert lines[0] == "A Benchmark Title For Long Documents"
    assert lines[-1] == "Accuracy of the model"
    assert extract_metadata([page]).title == "A Benchmark Title For Long Documents"


def test_rotated_words_set_apart_by_kerning_and_clockwise_line_order() -> None:
    turned = [
        (575, 700, "second|clockwise|line", False),
        (590, 700, "first|clockwise|line", False),
        (30, 300, "a|counter|clockwise|stamp", True),
    ]
    page = extract_pages(make_placed_pdf([[(72, 700, "Body|text")]], turned=[turned])).pages[0]
    assert page.text.split("\n") == [
        "a counter clockwise stamp",
        "first clockwise line",
        "second clockwise line",
        "Body text",
    ]


def test_a_page_with_few_words_is_one_column() -> None:
    page = [*_column(72, 700, "L", rows=3), *_column(320, 700, "R", rows=3)]  # 36 words
    text = extract_pages(make_placed_pdf([page])).pages[0].text
    left, right = _lines_of("L", 3), _lines_of("R", 3)
    assert text.split("\n") == [f"{a} {b}" for a, b in zip(left, right, strict=True)]


def test_find_gutter_needs_words_on_both_sides() -> None:
    def word(x0: float, top: float) -> dict[str, Any]:
        return {"text": "w", "x0": x0, "x1": x0 + 20, "top": top}

    lopsided = [word(72 + 25 * (i % 8), 14 * (i // 8)) for i in range(60)]  # all left of 306
    assert find_gutter(lopsided, 612, 8) is None
    assert find_gutter([], 612, 0) is None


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
    meta = extract_metadata(_pages("A Paper With A Title\n© 2999 Nobody. Copyright 2019 Someone."))
    assert meta.year == 2019


@pytest.mark.parametrize(
    ("line", "year"),
    [
        ("© 2026 The authors.", 2026),
        ("©2026", 2026),
        ("Copyright 2025 by the authors", 2025),
        ("Published as a conference paper at ICLR 2025", 2025),
        ("38th Conference on Neural Information Processing Systems (NeurIPS 2024).", 2024),
        ("Proceedings of the 62nd Annual Meeting, pages 1-9, 2024", 2024),
        ("Accepted to EMNLP 2023 Findings", 2023),
        ("IEEE IV 2026", 2026),
        ("Vancouver, Canada, NeurIPS 2024", 2024),
        ("Findings of ACL, EMNLP 2023", 2023),
    ],
)
def test_the_year_comes_from_a_publication_marker(line: str, year: int) -> None:
    text = f"A Paper About Long Documents\n{line}\nWe build on prior work (Chang et al., 2019)."
    assert extract_metadata(_pages(text)).year == year


@pytest.mark.parametrize(
    "body",
    [
        "Large models have struggled to keep pace (Chang et al., 2024), notably on reasoning.",
        "The transformer architecture by Vaswani (2017) marked a shift; GPT-2 (Radford, 2019).",
        "This review examines recent work (2018-2025) across many domains.",
        "Friday, November 17, 2000. The Year End 2000 performance review is due.",
        "We use a corpus published in Nature (Smith, 2019) and others.",
        "This view has been accepted by the community since 2018.",
        "Prior benchmarks (Liu et al., ACL 2023; Kim, EMNLP 2021) test short inputs.",
        "Prior benchmarks (Liu et al., 2023;\nKim, EMNLP 2021) test short inputs.",
    ],
)
def test_a_year_in_running_text_is_not_the_papers(body: str) -> None:
    meta = extract_metadata(_pages(f"A Paper About Long Documents\nAbstract\n{body}"))
    assert meta.year is None


def test_an_arxiv_stamp_read_from_rotated_text_gives_the_id_and_year() -> None:
    stamp = "arXiv:2502.07747v1  [cs.CL]  11 Feb 2025"
    body = [(72, 700, "WHODUNIT:|Evaluation|benchmark|for|culprit|detection")]
    data = make_placed_pdf([body], turned=[[(30, 250, stamp, True), (590, 700, "draft", False)]])
    page = extract_pages(data).pages[0]
    lines = page.text.split("\n")
    assert lines[:2] == ["arXiv:2502.07747v1 [cs.CL] 11 Feb 2025", "draft"]
    assert lines[2:] == ["WHODUNIT: Evaluation benchmark for culprit detection"]
    meta = extract_metadata([page])
    assert (meta.arxiv_id, meta.year) == ("2502.07747", 2025)
    assert meta.title == "WHODUNIT: Evaluation benchmark for culprit detection"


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


def test_page_text_loses_nul_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    """A NUL in a page's text never reaches the store (review of #479, R2-1)."""
    import literate.ingest.pdf as pdf

    monkeypatch.setattr(pdf, "page_text", lambda *_a, **_k: "Alpha\x00 beta")
    extraction = extract_pages(make_pdf([["Alpha beta"]]))
    assert [p.text for p in extraction.pages] == ["Alpha beta"]
