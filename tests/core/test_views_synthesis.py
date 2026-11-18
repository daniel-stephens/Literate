"""The synthesis view's citations: each key the report uses, with its paper and a label (H5-14)."""

from __future__ import annotations

from pathlib import Path

from literate.core.flow import ProjectFlow
from literate.core.models import PaperRecord
from literate.core.views import checkpoint_view, citation_label
from literate.export.citations import citation_keys


def _paper(pid: str, title: str, authors: list[str], year: int | None = 2024) -> PaperRecord:
    return PaperRecord(id=pid, title=title, authors=authors, year=year)


def test_label_by_number_of_authors() -> None:
    assert citation_label(_paper("a", "T", ["Jane Smith"])) == "Smith, 2024"
    assert citation_label(_paper("a", "T", ["Smith, Jane", "Lee, Ann"])) == "Smith & Lee, 2024"
    assert (
        citation_label(_paper("a", "T", ["Jane Smith", "Ann Lee", "Bo Wu"])) == "Smith et al., 2024"
    )
    assert citation_label(_paper("a", "T", ["Jane Smith"], year=None)) == "Smith, n.d."


def test_label_without_authors_uses_the_start_of_the_title() -> None:
    assert citation_label(_paper("a", "WHODUNIT: culprit detection", [])) == "WHODUNIT, 2024"
    long = citation_label(_paper("a", "A Comprehensive Framework for Narrative Benchmarking", []))
    assert long == "A Comprehensive Framework for N…, 2024"
    assert citation_label(_paper("a", "  ", [], year=None)) == "Untitled, n.d."
    assert citation_label(_paper("a", ": Subtitle only", [])) == ": Subtitle only, 2024"


def test_citations_in_order_of_first_use(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "syn", "Synthesis", "scoping")
    store = flow.store
    assert checkpoint_view(store, "synthesis").facts["citations"] == []  # no report yet
    papers = [
        _paper("p-a", "Alpha: one", ["Jane Smith"]),
        _paper("p-b", "Beta: two", ["Ann Lee", "Bo Wu"]),
        _paper("p-c", "Gamma", []),  # in the library, never cited
    ]
    for paper in papers:
        store.write_paper(paper)
    keys = citation_keys([store.read_paper(pid) for pid in store.list_papers()])
    ka, kb = keys["p-a"], keys["p-b"]
    store.write_version("report", f"# R\n\nOne [{kb}; {ka}]. Again [{ka}]. Not a key [nope].\n")
    citations = checkpoint_view(store, "synthesis").facts["citations"]
    assert citations == [
        {"key": kb, "paper_id": "p-b", "label": "Lee & Wu, 2024", "title": "Beta: two"},
        {"key": ka, "paper_id": "p-a", "label": "Smith, 2024", "title": "Alpha: one"},
    ]
