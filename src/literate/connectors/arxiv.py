"""arXiv through its Atom API (SPEC §3.6).

Ported from the prototype's ``documents/services/api_clients/arxiv_client.py``: the same query
endpoint and Atom parsing, now over https (plain http answers with a redirect and no body),
returning :class:`PaperRecord`s and raising :class:`ConnectorError` instead of returning empty
lists on failure.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable

import httpx2

from literate.connectors.base import (
    ConnectorError,
    HttpClient,
    SearchPage,
    check_query,
    record_id,
    total_of,
)
from literate.core.models import PaperRecord

API_URL = "https://export.arxiv.org/api/query"
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}
_VERSION = re.compile(r"v\d+$")
MIN_INTERVAL = 3.0
"""Seconds arXiv asks clients to leave between requests (its API terms of use)."""
RETRIES = 4
BACKOFF = 3.0
"""A 429 is retried after 3, 6, 12 and 24 s (``Retry-After`` wins when longer) before failing."""


class ArxivConnector:
    """Search arXiv; no API key needed."""

    name = "arxiv"

    def __init__(
        self,
        transport: httpx2.BaseTransport | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``transport`` replaces the network (tests replay recorded answers through it);
        ``sleep`` and ``clock`` replace real waiting (tests check the pacing with a fake clock)."""
        self._http = HttpClient(
            self.name,
            transport=transport,
            retries=RETRIES,
            backoff=BACKOFF,
            min_interval=MIN_INTERVAL,
            sleep=sleep,
            clock=clock,
        )

    def close(self) -> None:
        """Release the connection pool."""
        self._http.close()

    def __enter__(self) -> ArxivConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Papers matching ``query`` (arXiv search syntax, e.g. ``all:"long context"``)."""
        return self.search_page(query, limit).records

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the total hit count."""
        check_query(query, limit)
        response = self._http.get(
            API_URL,
            params={"search_query": query, "start": 0, "max_results": limit, "sortBy": "relevance"},
        )
        return parse_feed_page(response.text)

    def get(self, source_id: str) -> PaperRecord | None:
        """One paper by arXiv id (``2507.06415`` or ``2507.06415v3``)."""
        if not source_id.strip():
            raise ValueError("the arXiv id must not be empty")
        response = self._http.get(API_URL, params={"id_list": source_id, "max_results": 1})
        papers = parse_feed(response.text)
        return papers[0] if papers else None


def parse_feed(text: str) -> list[PaperRecord]:
    """The entries of an arXiv Atom feed as paper records.

    Raises:
        ConnectorError: the text is not an Atom feed.
    """
    return parse_feed_page(text).records


def parse_feed_page(text: str) -> SearchPage:
    """:func:`parse_feed` with the feed's ``opensearch:totalResults``.

    Raises:
        ConnectorError: the text is not an Atom feed.
    """
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ConnectorError(f"arxiv: the answer is not XML: {exc}") from exc
    if root.tag != f"{{{NS['atom']}}}feed":
        raise ConnectorError(f"arxiv: expected an Atom feed, got <{root.tag}>")
    papers = []
    for entry in root.findall("atom:entry", NS):
        paper = _entry(entry)
        if paper is not None:
            papers.append(paper)
    return SearchPage(papers, total_of(_text(root, "opensearch:totalResults")))


def _text(entry: ET.Element, path: str) -> str:
    node = entry.find(path, NS)
    return " ".join((node.text or "").split()) if node is not None else ""


def _entry(entry: ET.Element) -> PaperRecord | None:
    url = _text(entry, "atom:id")
    raw_id = url.rsplit("/abs/", 1)[-1] if "/abs/" in url else ""
    title = _text(entry, "atom:title")
    if not raw_id or not title:
        return None  # arXiv returns an entry titled "Error" for a bad id; not a paper
    arxiv_id = _VERSION.sub("", raw_id)
    published = _text(entry, "atom:published")
    pdf_url = next(
        (
            link.get("href", "")
            for link in entry.findall("atom:link", NS)
            if link.get("title") == "pdf" or link.get("type") == "application/pdf"
        ),
        f"https://arxiv.org/pdf/{arxiv_id}",
    )
    return PaperRecord(
        id=record_id("arxiv", arxiv_id),
        title=title,
        authors=[
            name
            for author in entry.findall("atom:author", NS)
            if (name := _text(author, "atom:name"))
        ],
        year=int(published[:4]) if published[:4].isdigit() else None,
        doi=_text(entry, "arxiv:doi") or None,
        abstract=_text(entry, "atom:summary") or None,
        venue=_text(entry, "arxiv:journal_ref") or None,
        url=f"https://arxiv.org/abs/{arxiv_id}",
        pdf_url=pdf_url,
        external_ids={"arxiv": arxiv_id},
        source="arxiv",
        found_via="search",
    )
