"""Crossref (SPEC §3.6): DOI registration metadata across publishers; no key needed.

``OPENALEX_EMAIL``, when set, is sent as ``mailto`` (Crossref's polite pool).
"""

from __future__ import annotations

import html
import re
from typing import Any

import httpx2

from literate.connectors.base import (
    ConnectorError,
    HttpClient,
    SearchPage,
    check_query,
    json_body,
    parse_each,
    path_id,
    record_id,
    strip_doi,
    total_of,
)
from literate.core.models import PaperRecord

API_URL = "https://api.crossref.org/works"
_TAG = re.compile(r"<[^>]+>")


class CrossrefConnector:
    """Search Crossref works."""

    name = "crossref"

    def __init__(
        self, email: str | None = None, transport: httpx2.BaseTransport | None = None
    ) -> None:
        """``transport`` replaces the network (tests replay recorded answers through it)."""
        self._email = email or None
        self._http = HttpClient(self.name, transport=transport)

    def _params(self, **params: Any) -> dict[str, Any]:
        return {**params, "mailto": self._email} if self._email else params

    def close(self) -> None:
        """Release the connection pool."""
        self._http.close()

    def __enter__(self) -> CrossrefConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Works matching ``query`` (bibliographic search)."""
        return self.search_page(query, limit).records

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the total hit count."""
        check_query(query, limit)
        data = json_body(self.name, self._http.get(API_URL, self._params(query=query, rows=limit)))
        message = data.get("message") if isinstance(data, dict) else None
        if not isinstance(message, dict):
            raise ConnectorError("crossref: expected an object with a message")
        records = parse_each(self.name, message.get("items"), parse_item)
        return SearchPage(records, total_of(message.get("total-results")))

    def get(self, source_id: str) -> PaperRecord | None:
        """One work by DOI; ``None`` if Crossref has no such DOI."""
        doi = strip_doi(source_id)
        if not doi:
            raise ValueError("the DOI must not be empty")
        response = self._http.get(f"{API_URL}/{path_id(doi)}", self._params(), not_found_ok=True)
        if response.status_code == 404:
            return None
        data = json_body(self.name, response)
        message = data.get("message") if isinstance(data, dict) else None
        if not isinstance(message, dict):
            raise ConnectorError("crossref: expected an object with a message")
        papers = parse_each(self.name, [message], parse_item)
        return papers[0] if papers else None


def plain_abstract(jats: str | None) -> str | None:
    """A Crossref abstract (JATS XML) as plain text: tags dropped, entities decoded."""
    if not jats:
        return None
    text = " ".join(html.unescape(_TAG.sub(" ", jats)).split())
    return re.sub(r"^abstract\s+", "", text, flags=re.IGNORECASE) or None


def parse_item(item: dict[str, Any]) -> PaperRecord | None:
    """One Crossref work as a paper record, or ``None`` without a DOI or title."""
    doi = strip_doi(item.get("DOI"))
    titles = item.get("title") or []
    if isinstance(titles, str):  # Crossref sends a list; a bare string is still one title
        titles = [titles]
    title = " ".join(str(titles[0]).split()) if titles else ""
    if not doi or not title:
        return None
    parts = ((item.get("issued") or {}).get("date-parts") or [[None]])[0]
    year = parts[0] if parts and isinstance(parts[0], int) else None
    authors = []
    for a in item.get("author") or []:
        name = " ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name")
        if name:
            authors.append(str(name).strip())
    venues = item.get("container-title") or []
    pdf = next(
        (
            link.get("URL")
            for link in item.get("link") or []
            if link.get("content-type") == "application/pdf"
        ),
        None,
    )
    return PaperRecord(
        id=record_id("crossref", doi),
        title=title,
        authors=authors,
        year=year,
        doi=doi,
        abstract=plain_abstract(item.get("abstract")),
        venue=str(venues[0]) if venues else None,
        url=item.get("URL") or f"https://doi.org/{doi}",
        pdf_url=pdf,
        external_ids={"doi": doi},
        source="crossref",
        found_via="search",
    )
