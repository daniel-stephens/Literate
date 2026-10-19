"""IEEE Xplore through its Metadata Search API (SPEC §3.6); needs ``IEEE_API_KEY``.

Ported from the prototype's ``documents/services/api_clients/ieee_client.py``: the same endpoint and
fields, returning :class:`PaperRecord`s and raising :class:`ConnectorError` instead of returning
empty lists. IEEE takes the key as a query parameter, so :class:`HttpClient` redacts it from every
error message. A PDF link is kept only for open-access articles (paywalled text is out of scope).
"""

from __future__ import annotations

from typing import Any

import httpx2

from literate.connectors.base import (
    ConnectorError,
    HttpClient,
    SearchPage,
    check_query,
    json_body,
    parse_each,
    record_id,
    strip_doi,
    total_of,
)
from literate.core.models import PaperRecord

API_URL = "https://ieeexploreapi.ieee.org/api/v1/search/articles"


class IeeeConnector:
    """Search IEEE Xplore; an API key is required."""

    name = "ieee"

    def __init__(self, api_key: str, transport: httpx2.BaseTransport | None = None) -> None:
        """``transport`` replaces the network (tests replay answers through it)."""
        if not api_key.strip():
            raise ValueError("IEEE Xplore needs an API key")
        self._key = api_key.strip()
        self._http = HttpClient(self.name, transport=transport, secrets=(self._key,))

    def close(self) -> None:
        """Release the connection pool."""
        self._http.close()

    def __enter__(self) -> IeeeConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Articles matching ``query`` (IEEE Xplore query text)."""
        return self.search_page(query, limit).records

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the total hit count."""
        check_query(query, limit)
        return self._articles({"querytext": query, "max_records": limit})

    def get(self, source_id: str) -> PaperRecord | None:
        """One article by IEEE article number."""
        number = source_id.strip()
        if not number.isdigit():
            raise ValueError(f"an IEEE article number is digits only, got {source_id!r}")
        papers = self._articles({"article_number": number}).records
        return papers[0] if papers else None

    def _articles(self, params: dict[str, Any]) -> SearchPage:
        response = self._http.get(API_URL, {**params, "format": "json", "apikey": self._key})
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"ieee: expected an object, got {type(data).__name__}")
        # with no hits the API leaves out ``articles`` (it answers ``{"total_records": 0, …}``)
        records = parse_each(self.name, data.get("articles", []), parse_article)
        return SearchPage(records, total_of(data.get("total_records")))


def parse_article(article: dict[str, Any]) -> PaperRecord | None:
    """One IEEE Xplore article as a paper record, or ``None`` without a number or title."""
    number = str(article.get("article_number") or "").strip()
    title = " ".join(str(article.get("title") or "").split())
    if not number or not title:
        return None
    authors = (article.get("authors") or {}).get("authors") or []
    year = str(article.get("publication_year") or "").strip()
    abstract = " ".join(str(article.get("abstract") or "").split())
    open_access = article.get("access_type") == "OPEN_ACCESS"
    return PaperRecord(
        id=record_id("ieee", number),
        title=title,
        authors=[name for a in authors if (name := str(a.get("full_name") or "").strip())],
        year=int(year) if year.isdigit() else None,
        doi=strip_doi(article.get("doi")),
        abstract=abstract or None,
        venue=article.get("publication_title") or None,
        url=article.get("html_url") or f"https://ieeexplore.ieee.org/document/{number}",
        pdf_url=(article.get("pdf_url") or None) if open_access else None,
        external_ids={"ieee": number},
        source="ieee",
        found_via="search",
    )
