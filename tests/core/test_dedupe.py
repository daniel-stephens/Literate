"""Duplicate detection and merging (issue H2-5)."""

from __future__ import annotations

import pytest

from literate.core.dedupe import (
    TITLE_RATIO,
    dedupe,
    is_arxiv_doi,
    merge_records,
    normalise_doi,
    same_paper,
    strip_doi,
    titles_match,
)
from literate.core.models import PaperRecord

TITLE = "Evaluating Long-Context Reasoning in Large Language Models"


def rec(id: str, title: str = TITLE, **kw: object) -> PaperRecord:
    return PaperRecord(id=id, title=title, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "doi"),
    [("https://doi.org/10.1/ABC", "10.1/abc"), ("DOI:10.1/x", "10.1/x"), ("", None), (None, None)],
)
def test_normalise_doi(value: str | None, doi: str | None) -> None:
    assert normalise_doi(value) == doi


def test_same_doi_any_case_is_the_same_paper() -> None:
    assert same_paper(
        rec("a", "One", doi="10.1/ABC"), rec("b", "Two", doi="https://doi.org/10.1/abc")
    )


def test_different_dois_are_different_papers_even_with_one_title() -> None:
    assert not same_paper(rec("a", doi="10.1/a"), rec("b", doi="10.1/b"))


def test_fuzzy_title_and_year() -> None:
    near = TITLE.replace("Models", "Model")  # a one-letter difference
    assert same_paper(rec("a", year=2024), rec("b", near, year=2024, doi="10.1/x"))  # one DOI
    assert same_paper(rec("a", year=2024), rec("b", near))  # one year missing
    assert not same_paper(rec("a", year=2024), rec("b", near, year=2023))  # years differ
    assert not same_paper(rec("a"), rec("b", "Evaluating short-context retrieval in small models"))


def test_titles_match_threshold_and_blank_titles() -> None:
    assert titles_match("Café: A Study!", "cafe a study")
    assert not titles_match("", "")
    assert TITLE_RATIO == 0.9


def test_merge_fills_gaps_and_keeps_identity() -> None:
    uploaded = rec(
        "p-123",
        authors=["A. Author"],
        file="paper.pdf",
        text_path="text/p-123.pages.json",
        page_count=9,
        source="upload",
        found_via="upload",
        external_ids={"arxiv": "2501.1"},
    )
    found = rec(
        "openalex-W1",
        "Evaluating long context reasoning in large language models",
        authors=["Someone Else"],
        doi="10.1/x",
        abstract="An abstract.",
        venue="A Venue",
        year=2025,
        pdf_url="https://x/pdf",
        url="https://x",
        external_ids={"openalex": "W1", "arxiv": "OTHER"},
        source="openalex",
        found_via="search",
    )
    merged = merge_records(uploaded, found)
    assert merged.id == "p-123" and merged.file == "paper.pdf" and merged.page_count == 9
    assert merged.text_path == "text/p-123.pages.json" and merged.title == TITLE
    assert merged.source == "upload" and merged.found_via == "upload"
    assert merged.authors == ["A. Author"]  # kept, not replaced
    assert merged.doi == "10.1/x" and merged.abstract == "An abstract." and merged.year == 2025
    assert merged.venue == "A Venue" and merged.pdf_url == "https://x/pdf"
    assert merged.external_ids == {"openalex": "W1", "arxiv": "2501.1"}  # the kept id wins
    assert merge_records(merged, found) is merged  # nothing new: the same object


def test_dedupe_against_the_library_and_within_the_batch() -> None:
    library = [rec("p-1", doi="10.1/seed", source="upload")]
    incoming = [
        rec("openalex-W1", "Something else", doi="10.1/SEED", abstract="filled"),  # the seed
        rec("openalex-W2", "A brand new paper on retrieval", year=2024),
        rec("arxiv-2", "A brand new paper on retrieval!", year=2024, doi="10.2/new"),  # W2 again
        rec("crossref-3", "Another new paper about reasoning", doi="10.3/x"),
        rec("s2-4", "Unrelated", doi="10.3/X"),  # crossref-3 by DOI
    ]
    result = dedupe(library, incoming)
    assert [r.id for r in result.added] == ["openalex-W2", "crossref-3"]
    assert result.added[0].doi == "10.2/new"  # filled from its duplicate in the batch
    assert [r.id for r in result.enriched] == ["p-1"]
    assert result.enriched[0].abstract == "filled"
    assert result.merged == (
        ("openalex-W1", "p-1"),
        ("arxiv-2", "openalex-W2"),
        ("s2-4", "crossref-3"),
    )
    assert result.duplicates == 3
    assert library[0].abstract is None  # the inputs are not modified


def test_dedupe_is_deterministic_and_idempotent() -> None:
    incoming = [
        rec(f"x-{n}", f"Paper number {n} on long documents", doi=f"10.9/{n}") for n in range(5)
    ]
    first = dedupe([], incoming)
    assert first == dedupe([], incoming)
    again = dedupe(list(first.added), incoming)  # merging the same records a second time
    assert again.added == () and again.duplicates == 5 and again.enriched == ()


def test_an_arxiv_doi_does_not_keep_a_preprint_and_its_publication_apart() -> None:
    preprint = rec("a", year=2024, doi="10.48550/arXiv.2401.01234")
    published = rec("b", year=2024, doi="10.18653/v1/2024.acl-long.1")
    assert same_paper(preprint, published)  # the title and year decide
    assert not same_paper(preprint, rec("c", "Another paper", year=2024, doi="10.1/x"))
    result = dedupe([preprint], [published])
    assert result.duplicates == 1 and result.added == ()
    assert is_arxiv_doi("https://doi.org/10.48550/ARXIV.2401.01234")
    assert not is_arxiv_doi("10.1/X") and not is_arxiv_doi(None)


def test_one_arxiv_doi_on_both_still_matches_and_two_arxiv_dois_need_the_title() -> None:
    doi = "10.48550/arXiv.2401.01234"
    assert same_paper(rec("a", year=2024, doi=doi), rec("b", "Other title", year=2025, doi=doi))
    v1 = rec("a", year=2024, doi=doi)
    other = rec("b", "Something else entirely", year=2024, doi="10.48550/arXiv.2402.05678")
    assert not same_paper(v1, other)  # different arXiv DOIs and different titles


@pytest.mark.parametrize(
    ("value", "doi"),
    [
        ("https://doi.org/10.1/X", "10.1/X"),
        ("http://dx.doi.org/10.1/x", "10.1/x"),
        ("DOI:10.1/x", "10.1/x"),
        (" 10.1/x ", "10.1/x"),
        ("", None),
        (None, None),
        ("https://doi.org/", None),
    ],
)
def test_strip_doi(value: str | None, doi: str | None) -> None:
    # moved here with strip_doi from tests/connectors when the connectors were taken out (#974)
    assert strip_doi(value) == doi
