"""Whether a PDF's text was read well, and the difficult layouts that must still read well
(H13-11): two columns, a table, a very long paper."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from literate.core.models import PageText, PaperRecord
from literate.core.store import ProjectStore
from literate.ingest.ingest import INGEST_ATTACHED, INGEST_DONE, ingest_file
from literate.ingest.pdf import extract_pages
from literate.ingest.quality import text_problems
from tests.ingest.pdfgen import Placed, make_pdf, make_placed_pdf

PROSE = (
    "Large language models are evaluated on reasoning over long documents in several ways, "
    "and each benchmark makes its own choices about length, question type and scoring. "
) * 6


def _pages(*texts: str) -> list[PageText]:
    return [PageText(page=number, text=text) for number, text in enumerate(texts, start=1)]


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


def test_running_text_has_no_problems() -> None:
    assert text_problems(_pages(PROSE, PROSE, PROSE)) == []
    assert text_problems(_pages(PROSE)) == []  # a one-page paper
    assert text_problems([]) == []


def test_pages_without_text_are_counted_when_they_are_more_than_a_few() -> None:
    # one blank page in ten (a blank verso, a full-page figure) is normal
    assert text_problems(_pages(*[PROSE] * 9, "")) == []
    problems = text_problems(_pages(PROSE, "", "  \n ", "12", PROSE, PROSE))
    assert problems == ["3 pages have no text out of 6: they may be scanned images."]
    # one page without text is never a problem alone, however short the paper
    assert text_problems(_pages(PROSE, "")) == []
    assert text_problems(_pages(PROSE, "", "")) == [
        "2 pages have no text out of 3: they may be scanned images."
    ]


def test_characters_the_pdf_does_not_describe_are_a_problem() -> None:
    garbled = " ".join(["(cid:12)(cid:40)", "word", "\ufffd\ufffdx", "text"] * 60)
    assert text_problems(_pages(garbled)) == [
        "50% of the words hold characters the PDF does not describe (a font without a "
        "character map)."
    ]
    # the odd unmapped glyph (a symbol in a formula) is not
    assert text_problems(_pages(PROSE + " (cid:3) " + PROSE)) == []


def test_words_run_together_are_a_problem_and_links_are_not() -> None:
    run_together = "Largelanguagemodelsareevaluatedonreasoningoverlongdocuments"
    assert len(run_together) >= 40
    problems = text_problems(_pages(" ".join([run_together, "and", "so", "on"] * 50)))
    assert problems == [
        "25% of the words are 40 characters or longer: the spaces between words were lost."
    ]
    link = "https://example.org/a/very/long/path/to/a/dataset/that/is/not/a/word/at/all"
    assert text_problems(_pages(" ".join([link, "see", "the", "data"] * 50))) == []
    assert text_problems(_pages(" ".join([f"(<{link}>)", "see", "the", "data"] * 50))) == []
    leaders = "." * 60  # a contents page's dot leaders are not words
    assert text_problems(_pages(" ".join(["Chapter", leaders, "12", "and"] * 50))) == []


def test_unmapped_glyphs_and_unspaced_scripts_are_not_words_run_together() -> None:
    # five unmapped glyphs are 40 characters: that is the font's problem, said once
    glyphs = "(cid:12)(cid:40)(cid:41)(cid:42)(cid:43)"
    assert len(glyphs) == 40
    problems = text_problems(_pages(" ".join([glyphs, "and", "so", "on"] * 50)))
    assert len(problems) == 1 and "does not describe" in problems[0]
    # Chinese and Japanese are written without spaces: a long run is a sentence, read well
    sentence = (
        "大型语言模型在长文档推理任务上的评估方法各不相同"
        "每个基准都有自己的选择包括长度问题类型和评分方式"
    )
    assert len(sentence) >= 40
    assert text_problems(_pages(" ".join([sentence, "LLM", "2024", "QA"] * 50))) == []


def test_very_little_text_on_every_page_is_a_problem_for_a_paper_not_a_poster() -> None:
    caption = "Figure 3: results on the long split."
    problems = text_problems(_pages(*[caption] * 12))
    assert problems == [
        "Half the pages with text hold 36 characters or fewer: most of the paper may be images."
    ]
    assert text_problems(_pages(caption, caption)) == []  # two pages: not judged on this
    # one full cover page does not hide ten scanned pages that carry only a stamp
    stamp = "Downloaded from a library on 3 March 2025; for personal use only. " * 2
    assert 100 < len(stamp) < 200
    assert text_problems(_pages(PROSE * 2, *[stamp] * 10)) == [
        f"Half the pages with text hold {len(stamp)} characters or fewer: most of the paper may "
        "be images."
    ]


def test_pages_that_failed_are_said_first_and_not_counted_as_blank() -> None:
    pages = _pages(PROSE, "", PROSE, PROSE)
    problems = text_problems(pages, ["page 2: ValueError: bad stream"])
    assert problems == ["1 page of 4 could not be read at all."]
    two = text_problems(_pages(PROSE, "", ""), ["page 2: x", "page 3: y"])
    assert two == ["2 pages of 3 could not be read at all."]


def test_ingest_records_the_problems_on_the_paper_and_in_the_event(store: ProjectStore) -> None:
    title = "A Scanned Paper With One Page Of Text About Language Models"
    store.add_file("scan.pdf", make_pdf([[title, *[PROSE[:80]] * 30], [], [], []]))
    paper = ingest_file(store, "scan.pdf").paper
    assert paper.text_problems == ["3 pages have no text out of 4: they may be scanned images."]
    assert store.read_paper(paper.id).text_problems == paper.text_problems
    (event,) = store.read("events")
    assert event.kind == INGEST_DONE and event.data["text_problems"] == paper.text_problems

    store.add_file("fine.pdf", make_pdf([[title + " Again", *[PROSE[:80]] * 30]] * 3))
    fine = ingest_file(store, "fine.pdf").paper
    assert fine.text_problems == [] and store.read("events")[-1].data["text_problems"] == []


def test_a_pdf_attached_to_an_imported_record_gets_its_problems_too(store: ProjectStore) -> None:
    title = "A Scanned Paper Found In A Database Export About Language Models"
    record = PaperRecord(
        id="imp-1", title=title, doi="10.1234/scan.1", source="scopus", found_via="import:r1"
    )
    store.write_paper(record)
    first = [title, "https://doi.org/10.1234/scan.1", *[PROSE[:80]] * 30]
    store.add_file("scan.pdf", make_pdf([first, [], []]))
    paper = ingest_file(store, "scan.pdf").paper
    assert paper.id == "imp-1" and paper.file == "scan.pdf"  # attached, not a new paper
    assert paper.text_problems == ["2 pages have no text out of 3: they may be scanned images."]
    event = store.read("events")[-1]
    assert event.kind == INGEST_ATTACHED and event.data["text_problems"] == paper.text_problems


# ---- layouts that must read well, and not be flagged ------------------------------------------


def _column(x: float, top: float, tag: str, rows: int) -> list[Placed]:
    words = ["models", "read", "long", "papers", "well"]
    return [(x, top - 14 * i, " ".join([f"{tag}{i}", *words])) for i in range(rows)]


def test_a_two_column_paper_reads_column_by_column_with_no_problem() -> None:
    page = [*_column(72, 700, "L", 40), *_column(320, 700, "R", 40)]
    pages = extract_pages(make_placed_pdf([page, page, page])).pages
    lines = pages[0].text.split("\n")
    assert [line.split()[0] for line in lines] == [f"L{i}" for i in range(40)] + [
        f"R{i}" for i in range(40)
    ]
    assert text_problems(pages) == []


def test_a_table_keeps_each_row_on_its_line_in_column_order_with_no_problem() -> None:
    rows = [
        ("Benchmark", "Papers", "Mean length"),
        ("NarrativeQA", "12", "58,000"),
        ("QuALITY", "7", "5,000"),
    ]
    table: list[Placed] = [
        (x, 600 - 16 * r, cell)
        for r, row in enumerate(rows)
        for x, cell in zip((72, 250, 400), row, strict=True)
    ]
    body: list[Placed] = [(72, 700 - 14 * i, PROSE[:90]) for i in range(5)]
    pages = extract_pages(make_placed_pdf([[*body, *table]])).pages
    lines = pages[0].text.split("\n")
    assert lines[-3:] == [
        "Benchmark Papers Mean length",
        "NarrativeQA 12 58,000",
        "QuALITY 7 5,000",
    ]
    assert text_problems(pages) == []


def test_a_very_long_paper_is_read_whole_in_reasonable_time(store: ProjectStore) -> None:
    title = "A Very Long Thesis On The Evaluation Of Language Models"
    count = 200
    data = make_pdf(
        [
            [title if n == 0 else f"Page {n + 1} of the thesis", *[PROSE[:90]] * 40]
            for n in range(count)
        ]
    )
    store.add_file("thesis.pdf", data)
    began = time.monotonic()
    paper = ingest_file(store, "thesis.pdf").paper
    assert time.monotonic() - began < 120
    assert paper.page_count == count and paper.text_problems == []
    pages = store.read_pages(paper.id)
    assert [p.page for p in pages] == list(range(1, count + 1))
    assert pages[-1].text.startswith(f"Page {count} of the thesis")  # the last page, not a cut
