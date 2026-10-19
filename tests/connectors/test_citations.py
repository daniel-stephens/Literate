"""References and citations from OpenAlex and Semantic Scholar (issue H2-6a); recorded answers."""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest

from literate.connectors.base import CitationSource, ConnectorError, PaperNotFoundError
from literate.connectors.openalex import OpenAlexConnector
from literate.connectors.semantic_scholar import SemanticScholarConnector
from literate.core.models import PaperRecord

FIXTURES = Path(__file__).parent / "fixtures"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _openalex(seen: list[httpx2.Request]) -> OpenAlexConnector:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.startswith("/works/"):
            if "missing" in request.url.path:
                return httpx2.Response(404, json={"error": "not found"})
            return httpx2.Response(200, text=_text("openalex_work_refs.json"))
        if request.url.params["filter"].startswith("openalex_id:"):
            return httpx2.Response(200, text=_text("openalex_references.json"))
        return httpx2.Response(200, text=_text("openalex_citations.json"))

    return OpenAlexConnector(transport=httpx2.MockTransport(handler))


def _s2(
    seen: list[httpx2.Request], answers: list[httpx2.Response] | None = None
) -> SemanticScholarConnector:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if answers:
            return answers.pop(0)
        if "missing" in request.url.path:
            return httpx2.Response(404, json={"error": "Paper not found"})
        name = (
            "s2_references.json"
            if request.url.path.endswith("/references")
            else "s2_citations.json"
        )
        return httpx2.Response(200, text=_text(name))

    connector = SemanticScholarConnector(transport=httpx2.MockTransport(handler))
    connector._http._sleep = lambda seconds: None  # no real backoff in a unit test
    return connector


def test_both_are_citation_sources() -> None:
    assert isinstance(OpenAlexConnector(), CitationSource)
    assert isinstance(SemanticScholarConnector(), CitationSource)


@pytest.mark.parametrize(
    ("paper", "openalex", "s2"),
    [
        (
            PaperRecord(
                id="a",
                title="t",
                doi="10.1/x",
                external_ids={"openalex": "W1", "s2": "abc", "arxiv": "2406.10149v2"},
            ),
            ["W1", "doi:10.1/x", "doi:10.48550/arXiv.2406.10149"],
            ["abc", "DOI:10.1/x", "ARXIV:2406.10149"],  # the version suffix is dropped
        ),
        (
            PaperRecord(id="b", title="t", doi="https://doi.org/10.1/X"),
            ["doi:10.1/X"],
            ["DOI:10.1/X"],
        ),
        (
            PaperRecord(
                id="c",
                title="t",
                doi="10.48550/arXiv.2406.10149",
                external_ids={"arxiv": "2406.10149"},
            ),
            ["doi:10.48550/arXiv.2406.10149"],  # the arXiv DOI is not asked twice
            ["DOI:10.48550/arXiv.2406.10149", "ARXIV:2406.10149"],
        ),
        (PaperRecord(id="d", title="t"), [], []),
    ],
)
def test_resolving_a_library_paper(paper: PaperRecord, openalex: list[str], s2: list[str]) -> None:
    assert OpenAlexConnector().resolve(paper) == openalex
    assert SemanticScholarConnector().resolve(paper) == s2


def test_openalex_references_in_one_request() -> None:
    seen: list[httpx2.Request] = []
    page = _openalex(seen).references("10.1038/nature14539", limit=3)
    work, batch = seen
    assert work.url.path == "/works/doi:10.1038/nature14539"
    assert work.url.params["select"] == "id,referenced_works"
    assert batch.url.params["filter"] == "openalex_id:W146900863|W170811313|W407547601"
    assert batch.url.params["per-page"] == "3"
    assert page.total == 53  # how many the work lists
    assert sorted(r.id for r in page.records) == [
        "openalex-W146900863",
        "openalex-W170811313",
        "openalex-W407547601",
    ]


def test_openalex_citations_by_work_id() -> None:
    seen: list[httpx2.Request] = []
    page = _openalex(seen).citations("doi:10.1038/nature14539", limit=3)
    work, cites = seen
    assert work.url.params["select"] == "id"
    assert cites.url.params["filter"] == "cites:W2919115771"
    assert page.total == 83390 and len(page.records) == 3
    assert page.records[0].title.startswith("Mastering the game of Go")


def test_openalex_unknown_work_and_no_references() -> None:
    with pytest.raises(PaperNotFoundError, match="openalex"):
        _openalex([]).references("doi:10.1/missing", 3)

    def empty(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"id": "https://openalex.org/W1", "referenced_works": []})

    page = OpenAlexConnector(transport=httpx2.MockTransport(empty)).references("W1", 3)
    assert page.records == [] and page.total == 0


@pytest.mark.parametrize(
    "answer",
    [
        {"id": "https://openalex.org/W1", "referenced_works": "W2"},
        ["not", "an", "object"],
    ],
)
def test_openalex_unreadable_work(answer: object) -> None:
    connector = OpenAlexConnector(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, json=answer))
    )
    with pytest.raises(ConnectorError, match="openalex"):
        connector.references("W1", 3)


def test_semantic_scholar_references_and_citations() -> None:
    seen: list[httpx2.Request] = []
    connector = _s2(seen)
    refs = connector.references("ARXIV:2406.10149", limit=3)
    cites = connector.citations("ARXIV:2406.10149", limit=3)
    assert seen[0].url.path == "/graph/v1/paper/ARXIV:2406.10149/references"
    assert seen[0].url.params["limit"] == "3"
    assert seen[1].url.path == "/graph/v1/paper/ARXIV:2406.10149/citations"
    assert refs.total is None and cites.total is None  # S2 gives no total here
    assert refs.records[0].title.startswith("Transformer-based Language Models")
    assert len(cites.records) == 3 and cites.records[0].source == "semantic_scholar"


def test_semantic_scholar_unresolved_references_are_left_out() -> None:
    answer = {"data": [{"citedPaper": {"paperId": None, "title": "Unknown"}}, {"citedPaper": None}]}
    connector = SemanticScholarConnector(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, json=answer))
    )
    assert connector.references("x", 5).records == []


def test_semantic_scholar_429_is_retried_and_404_is_not_found() -> None:
    seen: list[httpx2.Request] = []
    busy = httpx2.Response(429, text=_text("s2_rate_limited.json"))
    connector = _s2(seen, [busy])
    assert len(connector.references("ARXIV:2406.10149", 3).records) == 3
    assert len(seen) == 2
    with pytest.raises(PaperNotFoundError, match="semantic_scholar"):
        _s2([]).citations("DOI:10.1/missing", 3)


@pytest.mark.parametrize("answer", [{"data": "x"}, {"data": [1]}, [1]])
def test_semantic_scholar_unreadable_lists(answer: object) -> None:
    connector = SemanticScholarConnector(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, json=answer))
    )
    with pytest.raises(ConnectorError, match="semantic_scholar"):
        connector.citations("x", 3)


@pytest.mark.parametrize("build", [OpenAlexConnector, SemanticScholarConnector])
def test_lookups_check_their_arguments(build: type) -> None:
    seen: list[httpx2.Request] = []
    connector = build(
        transport=httpx2.MockTransport(lambda r: seen.append(r) or httpx2.Response(200))
    )
    for bad in [("", 3), ("x", 0), ("x", 101)]:
        with pytest.raises(ValueError):
            connector.references(*bad)
    assert seen == []
