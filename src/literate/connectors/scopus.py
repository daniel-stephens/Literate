"""Scopus through Elsevier's Search API (SPEC §3.6); needs ``SCOPUS_API_KEY``.

Ported from the prototype's ``documents/services/api_clients/scopus_client.py``: the same endpoint,
``X-ELS-APIKey`` header and entry fields (links are keyed ``@ref``, which the prototype read as
``@rel``). The STANDARD view has no abstract and only the first author; H2-5 fills the rest from
other sources. Scopus serves at most :data:`PAGE_SIZE` entries per request, so a larger ``limit`` is
fetched in pages.
"""

from __future__ import annotations

import re
from typing import Any

import httpx2

from literate.connectors.base import (
    ConnectorError,
    HttpClient,
    check_query,
    json_body,
    parse_each,
    record_id,
    strip_doi,
)
from literate.core.models import PaperRecord

API_URL = "https://api.elsevier.com/content/search/scopus"
PAGE_SIZE = 25
_EID = re.compile(r"^2-s2\.0-\d+$")


class ScopusConnector:
    """Search Scopus; an API key is required."""

    name = "scopus"

    def __init__(self, api_key: str, transport: httpx2.BaseTransport | None = None) -> None:
        """``transport`` replaces the network (tests replay answers through it)."""
        if not api_key.strip():
            raise ValueError("Scopus needs an API key")
        self._headers = {"X-ELS-APIKey": api_key.strip(), "Accept": "application/json"}
        self._http = HttpClient(self.name, transport=transport, secrets=(api_key.strip(),))

    def close(self) -> None:
        """Release the connection pool."""
        self._http.close()

    def __enter__(self) -> ScopusConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Documents matching ``query`` (Scopus syntax, e.g. ``TITLE-ABS-KEY(…)``)."""
        check_query(query, limit)
        papers: list[PaperRecord] = []
        start = 0
        while len(papers) < limit:
            count = min(PAGE_SIZE, limit - len(papers))
            entries, total = self._page(query, start, count)
            papers.extend(parse_each(self.name, entries, parse_entry))
            start += count
            if len(entries) < count or start >= total:
                break
        return papers[:limit]

    def get(self, source_id: str) -> PaperRecord | None:
        """One document by EID (``2-s2.0-…``) or DOI."""
        key = source_id.strip()
        if _EID.match(key):
            query = f"EID({key})"
        elif doi := strip_doi(key) if key.lower().startswith(("10.", "doi:", "http")) else None:
            query = f"DOI({doi})"
        else:
            raise ValueError(f"a Scopus id is an EID (2-s2.0-…) or a DOI, got {source_id!r}")
        entries, _ = self._page(query, 0, 1)
        papers = parse_each(self.name, entries, parse_entry)
        return papers[0] if papers else None

    def _page(self, query: str, start: int, count: int) -> tuple[list[Any], int]:
        response = self._http.get(
            API_URL,
            {"query": query, "start": start, "count": count, "view": "STANDARD"},
            headers=self._headers,
        )
        data = json_body(self.name, response)
        results = data.get("search-results") if isinstance(data, dict) else None
        if not isinstance(results, dict):
            raise ConnectorError("scopus: expected an object with search-results")
        entries = results.get("entry", [])
        if not isinstance(entries, list):
            raise ConnectorError(
                f"scopus: expected a list of entries, got {type(entries).__name__}"
            )
        # an empty result set is one entry holding only an error message
        entries = [e for e in entries if not (isinstance(e, dict) and "error" in e)]
        total = str(results.get("opensearch:totalResults") or "0")
        return entries, int(total) if total.isdigit() else 0


def parse_entry(entry: dict[str, Any]) -> PaperRecord | None:
    """One Scopus search entry as a paper record, or ``None`` without an EID or title."""
    eid = str(entry.get("eid") or "").strip()
    title = " ".join(str(entry.get("dc:title") or "").split())
    if not eid or not title:
        return None
    cover = str(entry.get("prism:coverDate") or "")
    creator = str(entry.get("dc:creator") or "").strip()
    links = {
        link.get("@ref"): link.get("@href")
        for link in entry.get("link") or []
        if isinstance(link, dict)
    }
    pmid = str(entry.get("pubmed-id") or "").strip()
    return PaperRecord(
        id=record_id("scopus", eid),
        title=title,
        authors=[creator] if creator else [],
        year=int(cover[:4]) if cover[:4].isdigit() else None,
        doi=strip_doi(entry.get("prism:doi")),
        abstract=" ".join(str(entry.get("dc:description") or "").split()) or None,
        venue=entry.get("prism:publicationName") or None,
        url=links.get("scopus") or entry.get("prism:url") or None,
        pdf_url=None,
        external_ids={"scopus": eid, **({"pmid": pmid} if pmid else {})},
        source="scopus",
        found_via="search",
    )
