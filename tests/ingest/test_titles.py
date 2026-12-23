"""A paper's title read from the layout of its first page (H13-11b, #431): the largest type at the
top of the page, with the text heuristics as the fallback."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.store import ProjectStore
from literate.ingest.ingest import ingest_file
from literate.ingest.metadata import extract_metadata
from literate.ingest.pdf import extract_pages
from tests.ingest.pdfgen import Sized, make_pdf, make_sized_pdf

BODY = "Large language models are evaluated on long documents in several ways"


def _body(top: float = 600, rows: int = 12) -> list[Sized]:
    return [(72, top - 14 * i, 10, f"{BODY} {i}") for i in range(rows)]


def _title_of(page: list[Sized]) -> tuple[str | None, str | None]:
    """What the layout says, and the title the paper gets."""
    extraction = extract_pages(make_sized_pdf([page]))
    return extraction.title, extract_metadata(extraction.pages, extraction.title).title


def test_an_author_line_under_the_title_is_not_the_title_or_part_of_it() -> None:
    # #431: 'Cem Anil 1 2 3 Esin Durmus…' became a title, and other titles took the authors on
    page: list[Sized] = [
        (72, 740, 17, "Many-shot Jailbreaking"),
        (72, 715, 11, "Cem Anil 1 2 3 Esin Durmus 1 Mrinank Sharma 1 Joe Benton 1"),
        (72, 700, 11, "Michael J. Ryan* Danmei Xu Chris Nivera"),
        *_body(),
    ]
    assert _title_of(page) == ("Many-shot Jailbreaking", "Many-shot Jailbreaking")


def test_a_title_wrapped_over_lines_is_read_whole_even_after_a_colon() -> None:
    # #431: 'Great, Now Write an Article About That:' was cut at the colon
    page: list[Sized] = [
        (72, 740, 17, "Great, Now Write an Article About That:"),
        (72, 720, 17, "The Crescendo Multi-Turn LLM Jailbreak Attack"),
        (72, 695, 11, "Mark Russinovich, Ahmed Salem, Ronen Eldan"),
        *_body(),
    ]
    whole = "Great, Now Write an Article About That: The Crescendo Multi-Turn LLM Jailbreak Attack"
    assert _title_of(page) == (whole, whole)
    three: list[Sized] = [
        (72, 740, 17, "IHEval: Evaluating Language Models on Following"),
        (72, 720, 17, "the Instruction Hierarchy, With 3,538 Examples"),
        (72, 700, 17, "Across Nine Tasks"),
        *_body(),
    ]
    assert _title_of(three)[1] == (
        "IHEval: Evaluating Language Models on Following the Instruction Hierarchy, "
        "With 3,538 Examples Across Nine Tasks"
    )


def test_a_small_caps_title_is_read_as_its_words() -> None:
    page: list[Sized] = [
        (72, 740, 17, "D|^ETECTIVE|QA: E|^VALUATING| L|^ONG|-C|^ONTEXT| R|^EASONING"),
        (72, 715, 11, "Zhe Xu, Jiasheng Ye, Xiangyang Liu"),
        *_body(),
    ]
    assert _title_of(page)[1] == "DETECTIVEQA: EVALUATING LONG-CONTEXT REASONING"


def test_a_drop_cap_or_a_running_head_is_not_the_title() -> None:
    page: list[Sized] = [
        (
            72,
            770,
            9,
            "Flynt (2026) OrgForge-IT: An Insider Threat Detection Benchmark",
        ),  # running head
        (72, 740, 17, "OrgForge-IT: A Verifiable Synthetic Benchmark"),
        (72, 700, 40, "M"),  # a drop cap, larger than the title
        *_body(),
    ]
    assert _title_of(page)[1] == "OrgForge-IT: A Verifiable Synthetic Benchmark"


def test_large_type_further_down_or_after_a_break_is_not_added() -> None:
    page: list[Sized] = [
        (72, 740, 17, "A Benchmark For Reasoning Over Long Documents"),
        (72, 715, 11, "Ann Author, Bob Writer"),
        (72, 690, 17, "1 Introduction and Motivation"),  # the same large type, after the authors
        *_body(600, 14),
        (72, 300, 30, "A Poster Heading In The Lower Half Of The Page"),
    ]
    assert _title_of(page)[1] == "A Benchmark For Reasoning Over Long Documents"


def test_a_page_in_one_size_of_type_says_nothing_and_the_text_is_searched() -> None:
    lines = ["A Benchmark Title For Long Documents", "Ann Author, Bob Writer", "Abstract", BODY]
    extraction = extract_pages(make_pdf([lines]))
    assert extraction.title is None
    assert extract_metadata(extraction.pages, extraction.title).title == lines[0]
    # nearly the same size is not a title either: it must stand out from the body
    close: list[Sized] = [(72, 740, 11, "A Heading Barely Larger Than The Text"), *_body()]
    assert extract_pages(make_sized_pdf([close])).title is None


@pytest.mark.parametrize(
    "large",
    [
        "Ann Author, Bob Writer and Cy Third",  # the authors set large
        "arXiv:2502.07747v1 [cs.CL] 11 Feb 2025",
        "Proceedings of the 2024 Conference on Things",
        "Acknowledgements",  # one word
    ],
)
def test_large_type_that_cannot_be_a_title_falls_back_to_the_text(large: str) -> None:
    page: list[Sized] = [
        (72, 740, 17, large),
        (72, 700, 10, "A Study Of Models Reading Long Documents"),
        (72, 686, 10, "Ann Author, Bob Writer"),
        *_body(640),
    ]
    layout, title = _title_of(page)
    assert layout == large  # the layout offers it; it is refused as a title
    assert title == "A Study Of Models Reading Long Documents"  # found in the text instead


def test_a_large_abstract_heading_is_not_a_title_and_none_is_invented() -> None:
    # the heading comes first in the text too, so the text search gives none either
    page: list[Sized] = [(72, 740, 17, "Abstract: Summary"), *_body()]
    assert _title_of(page) == ("Abstract: Summary", None)


def test_a_footnote_mark_between_title_lines_does_not_cut_the_title() -> None:
    page: list[Sized] = [
        (72, 740, 17, "A Benchmark For Reasoning Over"),
        (330, 728, 8, "*"),  # a raised mark, set apart: a line of its own between the two
        (72, 720, 17, "Very Long Documents"),
        (72, 695, 11, "Ann Author, Bob Writer"),
        *_body(),
    ]
    assert _title_of(page)[1] == "A Benchmark For Reasoning Over Very Long Documents"


def test_a_title_hyphenated_at_a_line_break_is_joined() -> None:
    page: list[Sized] = [
        (72, 740, 17, "Evaluating Multi-Step Reason-"),
        (72, 720, 17, "ing Over Long-"),
        (72, 700, 17, "Context Narratives"),
        *_body(),
    ]
    # a hyphen before a capital is the title's own, kept with no space after it
    assert _title_of(page)[1] == "Evaluating Multi-Step Reasoning Over Long-Context Narratives"


def test_a_title_line_of_years_in_the_titles_type_is_kept() -> None:
    page: list[Sized] = [
        (72, 740, 17, "A Survey of Evaluation Methods,"),
        (72, 720, 17, "2020-2024"),
        (72, 695, 11, "Ann Author, Bob Writer"),
        *_body(),
    ]
    assert _title_of(page)[1] == "A Survey of Evaluation Methods, 2020-2024"


def test_a_nul_in_the_title_does_not_reach_the_paper(monkeypatch: pytest.MonkeyPatch) -> None:
    # Postgres stores no NUL: a title holding one would make the whole paper fail to ingest
    monkeypatch.setattr(
        "literate.ingest.pdf.layout_title", lambda *args: "A Bench\x00mark For Long Documents"
    )
    page: list[Sized] = [(72, 740, 17, "A Benchmark For Long Documents"), *_body()]
    extraction = extract_pages(make_sized_pdf([page]))
    assert extraction.title == "A Benchmark For Long Documents"
    assert "\x00" not in (extract_metadata(extraction.pages, extraction.title).title or "")


def test_a_very_long_run_of_large_type_is_cut_to_four_lines_and_300_characters() -> None:
    page: list[Sized] = [
        (72, 740 - 20 * i, 17, f"Line {i} of a heading that goes on and on") for i in range(8)
    ]
    layout, title = _title_of([*page, *_body(500, 20)])
    assert layout is not None and layout.count("Line") == 4
    long_line: list[Sized] = [(72, 740 - 20 * i, 17, "word " * 30) for i in range(4)]
    assert len(_title_of([*long_line, *_body(500, 20)])[1] or "") == 300


def test_a_failure_reading_the_layout_keeps_the_page_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object) -> str:
        raise ValueError("no sizes")

    monkeypatch.setattr("literate.ingest.pdf.layout_title", broken)
    page: list[Sized] = [(72, 740, 17, "A Benchmark For Reasoning Over Long Documents"), *_body()]
    extraction = extract_pages(make_sized_pdf([page]))
    assert extraction.title is None and extraction.warnings == ["title: ValueError: no sizes"]
    assert extraction.pages[0].text.startswith("A Benchmark For Reasoning")  # the text is kept


def test_a_title_the_layout_could_not_give_is_not_a_page_read_poorly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # H13-11a counts the pages that failed as a text problem; a failed title is not one of them
    def broken(*args: object) -> str:
        raise ValueError("no sizes")

    monkeypatch.setattr("literate.ingest.pdf.layout_title", broken)
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    page: list[Sized] = [(72, 740, 17, "A Benchmark For Reasoning Over Long Documents"), *_body()]
    store.add_file("paper.pdf", make_sized_pdf([page, page, page]))
    result = ingest_file(store, "paper.pdf")
    assert result.warnings == ("title: ValueError: no sizes",)  # still reported
    assert result.paper.text_problems == []
    assert result.paper.title.startswith("A Benchmark For Reasoning")  # from the text


def test_ingest_gives_the_paper_its_layout_title(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    page: list[Sized] = [
        (72, 740, 17, "EnronQA: Towards Personalized RAG"),
        (72, 720, 17, "over Private Documents"),
        (72, 695, 11, "Michael J. Ryan* Danmei Xu Chris Nivera"),
        *_body(),
    ]
    store.add_file("enron.pdf", make_sized_pdf([page]))
    paper = ingest_file(store, "enron.pdf").paper
    assert paper.title == "EnronQA: Towards Personalized RAG over Private Documents"
    assert store.read("events")[-1].data["title_found"] is True
