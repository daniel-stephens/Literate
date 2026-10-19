"""BibTeX and CSV export of paper records (issue #60, H4-4 part 1)."""

from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path

from literate.core.models import PaperRecord
from literate.core.store import ProjectStore
from literate.export.citations import (
    BIBTEX_ARTIFACT,
    CSV_ARTIFACT,
    CSV_COLUMNS,
    citation_key,
    export_library,
    papers_to_bibtex,
    papers_to_csv,
)


def _paper(paper_id: str = "p-abc", **extra: object) -> PaperRecord:
    base: dict[str, object] = {"id": paper_id, "title": f"Paper {paper_id}"}
    return PaperRecord.model_validate({**base, **extra})


def test_bibtex_fields_and_escaping() -> None:
    paper = _paper(
        title=r"Costs & Benefits of {LLMs}",
        authors=["Ada Lovelace", "Alan Turing"],
        year=2024,
        venue="Nature",
        doi="10.1000/xyz",
        url="https://example.test/p",
        abstract="A 50% result_set.",
        external_ids={"pmid": "9", "arxiv": "2401.00001"},
    )
    text = papers_to_bibtex([paper])
    assert text.startswith("@article{Lovelace2024Costspabc,\n")
    assert "    title = {Costs \\& Benefits of \\{LLMs\\}},\n" in text
    assert "    author = {Ada Lovelace and Alan Turing},\n" in text
    assert "    year = {2024},\n" in text
    assert "    journal = {Nature},\n" in text
    assert "    doi = {10.1000/xyz},\n" in text
    assert "    url = {https://example.test/p},\n" in text
    assert "    pmid = {9},\n" in text
    assert "    eprint = {2401.00001},\n" in text
    assert "    archivePrefix = {arXiv},\n" in text
    assert "    abstract = {A 50\\% result\\_set.}\n" in text
    assert text.endswith("}\n")
    assert r"\textbackslash{}" in papers_to_bibtex([_paper(title=r"a\b")])


def test_citation_keys_stay_unique() -> None:
    first = _paper("p-1", title="Same", authors=["Ada Lovelace"], year=2020)
    second = _paper("p-2", title="Same", authors=["Ada Lovelace"], year=2020)
    assert citation_key(first) != citation_key(second)
    assert citation_key(first).endswith("p1")
    assert citation_key(second).endswith("p2")
    long = _paper("p-deadbeef0001", title="Title", authors=["A" * 80], year=2020)
    key = citation_key(long)
    assert len(key) <= 50
    assert key.endswith("pdeadbeef0001")
    bare = _paper("p-x", title="  ", authors=["  "], year=None)
    assert citation_key(bare) == "NODATEpx"


def test_bibtex_entry_types() -> None:
    article = papers_to_bibtex([_paper(venue="NeurIPS")])
    book = papers_to_bibtex([_paper(external_ids={"isbn": "978-0-000"})])
    misc = papers_to_bibtex([_paper()])
    # a venue wins over an ISBN, matching the prototype (journal, then isbn)
    both = papers_to_bibtex([_paper(venue="Press", external_ids={"isbn": "978-1"})])
    assert article.startswith("@article{")
    assert book.startswith("@book{")
    assert "isbn = {978-0-000}" in book
    assert misc.startswith("@misc{")
    assert both.startswith("@article{")


def test_csv_rows_and_quoting() -> None:
    paper = _paper(
        title="Costs, benefits",
        authors=["Lovelace, Ada", "Turing, Alan"],
        year=2024,
        venue="Nature",
        doi="10.1000/xyz",
        url="https://example.test/p",
        pdf_url="https://example.test/p.pdf",
        abstract='Says "hello"',
        external_ids={"isbn": "978", "pmid": "9", "arxiv_id": "2401.1"},
        source="pubmed",
        found_via="search:run-1",
        file="paper.pdf",
    )
    rows = list(csv.reader(StringIO(papers_to_csv([paper]))))
    assert rows[0] == list(CSV_COLUMNS)
    by_name = dict(zip(CSV_COLUMNS, rows[1], strict=True))
    assert by_name["title"] == "Costs, benefits"
    assert by_name["authors"] == "Lovelace, Ada; Turing, Alan"
    assert by_name["year"] == "2024"
    assert by_name["arxiv_id"] == "2401.1"
    assert by_name["abstract"] == 'Says "hello"'
    assert by_name["source"] == "pubmed"
    assert by_name["file"] == "paper.pdf"
    assert len(rows) == 2


def test_empty_library() -> None:
    assert papers_to_bibtex([]) == ""
    rows = list(csv.reader(StringIO(papers_to_csv([]))))
    assert rows == [list(CSV_COLUMNS)]


def test_export_library_writes_report_artifacts(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    store.write_paper(_paper("p-b", title="Second", year=2021))
    store.write_paper(_paper("p-a", title="First", year=None))
    bibtex, table = export_library(store)
    assert store.read_report_artifact(BIBTEX_ARTIFACT) == bibtex
    assert store.read_report_artifact(CSV_ARTIFACT) == table
    assert bibtex.index("@misc{NODATEFirstpa,") < bibtex.index("@misc{2021Seconpb,")
    ids = [row[0] for row in csv.reader(StringIO(table))]
    assert ids == ["id", "p-a", "p-b"]
    years = [row[3] for row in csv.reader(StringIO(table))]
    assert years[1] == ""
