"""Semantic Scholar's Graph API (SPEC §3.6): computer science and biomedicine; no key needed.

``SEMANTIC_SCHOLAR_API_KEY``, when set, is sent as ``x-api-key`` (higher rate limits); without it
the API often answers 429, which :class:`HttpClient` retries with backoff.
"""

from __future__ import annotations

from typing import Any

import httpx2

from literate.connectors.base import (
    ConnectorError,
    HttpClient,
    PaperNotFoundError,
    SearchPage,
    arxiv_id,
    check_query,
    json_body,
    parse_each,
    path_id,
    record_id,
    strip_doi,
    total_of,
)
from literate.core.models import PaperRecord

API_URL = "https://api.semanticscholar.org/graph/v1/paper"
FIELDS = "title,authors,year,abstract,venue,externalIds,url,openAccessPdf"


class SemanticScholarConnector:
    """Search Semantic Scholar papers."""

    name = "semantic_scholar"

    def __init__(
        self, api_key: str | None = None, transport: httpx2.BaseTransport | None = None
    ) -> None:
        """``transport`` replaces the network (tests replay recorded answers through it)."""
        self._headers = {"x-api-key": api_key} if api_key else None
        self._http = HttpClient(self.name, transport=transport)

    def close(self) -> None:
        """Release the connection pool."""
        self._http.close()

    def __enter__(self) -> SemanticScholarConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Papers matching ``query`` (relevance search)."""
        return self.search_page(query, limit).records

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the total hit count."""
        check_query(query, limit)
        response = self._http.get(
            f"{API_URL}/search",
            {"query": query, "limit": limit, "fields": FIELDS},
            headers=self._headers,
        )
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"semantic_scholar: expected an object, got {type(data).__name__}")
        # with no hits the API leaves out ``data`` (it answers ``{"total": 0, "offset": 0}``)
        records = parse_each(self.name, data.get("data", []), parse_paper)
        return SearchPage(records, total_of(data.get("total")))

    def get(self, source_id: str) -> PaperRecord | None:
        """One paper by S2 id, or ``DOI:…``/``ARXIV:…``/``PMID:…``; ``None`` if unknown."""
        if not source_id.strip():
            raise ValueError("the Semantic Scholar id must not be empty")
        response = self._http.get(
            f"{API_URL}/{path_id(source_id)}",
            {"fields": FIELDS},
            headers=self._headers,
            not_found_ok=True,
        )
        if response.status_code == 404:
            return None
        papers = parse_each(self.name, [json_body(self.name, response)], parse_paper)
        return papers[0] if papers else None

    def resolve(self, paper: PaperRecord) -> list[str]:
        """The paper's S2 id, ``DOI:<DOI>`` and ``ARXIV:<id>``, those it has, in that order."""
        keys = []
        if paper.external_ids.get("s2"):
            keys.append(paper.external_ids["s2"])
        doi = strip_doi(paper.doi)
        if doi:
            keys.append(f"DOI:{doi}")
        arxiv = arxiv_id(paper)
        if arxiv:
            keys.append(f"ARXIV:{arxiv}")
        return keys

    def references(self, source_id: str, limit: int = 20) -> SearchPage:
        """The papers ``source_id`` cites; S2 gives no total for this list."""
        return self._linked(source_id, "references", "citedPaper", limit)

    def citations(self, source_id: str, limit: int = 20) -> SearchPage:
        """The papers citing ``source_id``; S2 gives no total for this list."""
        return self._linked(source_id, "citations", "citingPaper", limit)

    def _linked(self, source_id: str, path: str, key: str, limit: int) -> SearchPage:
        check_query(source_id, limit)
        response = self._http.get(
            f"{API_URL}/{path_id(source_id)}/{path}",
            {"fields": FIELDS, "limit": limit},
            headers=self._headers,
            not_found_ok=True,
        )
        if response.status_code == 404:
            raise PaperNotFoundError(f"semantic_scholar: no paper {source_id.strip()!r}")
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"semantic_scholar: expected an object, got {type(data).__name__}")
        items = data.get("data", [])
        if not isinstance(items, list):
            raise ConnectorError("semantic_scholar: expected a list of linked papers")
        # an unresolved reference comes back with ``paperId: null``; parse_paper leaves it out
        linked = [item.get(key) if isinstance(item, dict) else item for item in items]
        return SearchPage(parse_each(self.name, [p for p in linked if p is not None], parse_paper))


def parse_paper(paper: dict[str, Any]) -> PaperRecord | None:
    """One Semantic Scholar paper as a paper record, or ``None`` without an id or title."""
    paper_id = str(paper.get("paperId") or "")
    title = " ".join(str(paper.get("title") or "").split())
    if not paper_id or not title:
        return None
    ids = paper.get("externalIds") or {}
    external = {"s2": paper_id}
    for key, name in (("ArXiv", "arxiv"), ("PubMed", "pmid"), ("CorpusId", "s2_corpus")):
        if ids.get(key):
            external[name] = str(ids[key])
    pdf = paper.get("openAccessPdf") or {}
    year = paper.get("year")
    abstract = " ".join(str(paper.get("abstract") or "").split())
    return PaperRecord(
        id=record_id("semantic_scholar", paper_id),
        title=title,
        authors=[
            name for a in paper.get("authors") or [] if (name := str(a.get("name") or "").strip())
        ],
        year=int(year) if isinstance(year, int) else None,
        doi=strip_doi(ids.get("DOI")),
        abstract=abstract or None,
        venue=paper.get("venue") or None,
        url=paper.get("url") or f"https://www.semanticscholar.org/paper/{paper_id}",
        pdf_url=pdf.get("url") or None,
        external_ids=external,
        source="semantic_scholar",
        found_via="search",
    )
