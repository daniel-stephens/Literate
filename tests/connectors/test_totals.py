"""Every connector reports the database's total hit count (issue H2-4a); recorded answers only."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

from literate.connectors.arxiv import ArxivConnector
from literate.connectors.base import Connector, SearchPage, total_of
from literate.connectors.crossref import CrossrefConnector
from literate.connectors.ieee import IeeeConnector
from literate.connectors.openalex import OpenAlexConnector
from literate.connectors.pubmed import PubmedConnector
from literate.connectors.scopus import ScopusConnector
from literate.connectors.semantic_scholar import SemanticScholarConnector

FIXTURES = Path(__file__).parent / "fixtures"


def _replay(name: str, efetch: str | None = None) -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if efetch and request.url.path.endswith("efetch.fcgi"):
            return httpx2.Response(200, text=(FIXTURES / efetch).read_text(encoding="utf-8"))
        return httpx2.Response(200, text=(FIXTURES / name).read_text(encoding="utf-8"))

    return httpx2.MockTransport(handler)


CASES: list[tuple[str, Callable[[], Connector], int, int]] = [
    ("arxiv", lambda: ArxivConnector(transport=_replay("arxiv_search.xml")), 982, 3),
    (
        "pubmed",
        lambda: PubmedConnector(transport=_replay("pubmed_esearch.json", "pubmed_efetch.xml")),
        12921,
        3,
    ),
    ("openalex", lambda: OpenAlexConnector(transport=_replay("openalex_search.json")), 287135, 3),
    (
        "semantic_scholar",
        lambda: SemanticScholarConnector(transport=_replay("s2_search.json")),
        102590,
        3,
    ),
    ("crossref", lambda: CrossrefConnector(transport=_replay("crossref_search.json")), 2086885, 3),
    ("ieee", lambda: IeeeConnector("k", transport=_replay("ieee_search.json")), 2, 2),
    ("scopus", lambda: ScopusConnector("k", transport=_replay("scopus_search.json")), 2, 2),
]


@pytest.mark.parametrize(("name", "build", "total", "returned"), CASES, ids=[c[0] for c in CASES])
def test_search_page_reports_the_total(
    name: str, build: Callable[[], Connector], total: int, returned: int
) -> None:
    with build() as connector:  # type: ignore[attr-defined]
        page = connector.search_page("long context reasoning", limit=3)
        assert isinstance(page, SearchPage) and connector.name == name
        assert page.total == total and len(page.records) == returned
        again = connector.search("long context reasoning", limit=3)
        assert [r.id for r in again] == [r.id for r in page.records]


def test_a_missing_total_is_none() -> None:
    answer = {"results": []}  # no ``meta``
    transport = httpx2.MockTransport(lambda r: httpx2.Response(200, json=answer))
    assert OpenAlexConnector(transport=transport).search_page("x", 1) == SearchPage([], None)


@pytest.mark.parametrize(
    ("value", "total"),
    [(5, 5), ("12", 12), (" 7 ", 7), (0, 0), (-1, None), ("x", None), (None, None), (True, None)],
)
def test_total_of(value: object, total: int | None) -> None:
    assert total_of(value) == total
