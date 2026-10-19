"""OpenAlex (SPEC §3.6): open metadata for works across all fields; no key needed.

``OPENALEX_EMAIL``, when set, is sent as ``mailto`` to use OpenAlex's polite pool.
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

API_URL = "https://api.openalex.org/works"


class OpenAlexConnector:
    """Search OpenAlex works."""

    name = "openalex"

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

    def __enter__(self) -> OpenAlexConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Works matching ``query`` (full-text search over titles, abstracts and more)."""
        return self.search_page(query, limit).records

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the total hit count."""
        check_query(query, limit)
        response = self._http.get(API_URL, self._params(search=query, **{"per-page": limit}))
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"openalex: expected an object, got {type(data).__name__}")
        records = parse_each(self.name, data.get("results"), parse_work)
        meta = data.get("meta")
        return SearchPage(records, total_of(meta.get("count") if isinstance(meta, dict) else None))

    def get(self, source_id: str) -> PaperRecord | None:
        """One work by OpenAlex id (``W123…``) or DOI; ``None`` if OpenAlex has no such work."""
        key = source_id.strip()
        if not key:
            raise ValueError("the OpenAlex id must not be empty")
        if key.lower().startswith("10."):
            key = f"doi:{key}"
        response = self._http.get(f"{API_URL}/{path_id(key)}", self._params(), not_found_ok=True)
        if response.status_code == 404:
            return None
        papers = parse_each(self.name, [json_body(self.name, response)], parse_work)
        return papers[0] if papers else None

    def resolve(self, paper: PaperRecord) -> list[str]:
        """The paper's OpenAlex id, its ``doi:<DOI>`` and its arXiv DOI, those it has, in order."""
        keys = []
        if paper.external_ids.get("openalex"):
            keys.append(paper.external_ids["openalex"])
        doi = strip_doi(paper.doi)
        if doi:
            keys.append(f"doi:{doi}")
        arxiv = arxiv_id(paper)
        if arxiv and f"doi:10.48550/arxiv.{arxiv}".casefold() not in {k.casefold() for k in keys}:
            keys.append(f"doi:10.48550/arXiv.{arxiv}")
        return keys

    def references(self, source_id: str, limit: int = 20) -> SearchPage:
        """The works ``source_id`` cites, fetched in one request; the total is how many it lists."""
        check_query(source_id, limit)
        work = self._work(source_id, "id,referenced_works")
        cited = work.get("referenced_works") or []
        if not isinstance(cited, list):
            raise ConnectorError("openalex: referenced_works is not a list")
        ids = [str(w).rsplit("/", 1)[-1] for w in cited][:limit]
        if not ids:
            return SearchPage([], len(cited))
        response = self._http.get(
            API_URL, self._params(filter="openalex_id:" + "|".join(ids), **{"per-page": limit})
        )
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"openalex: expected an object, got {type(data).__name__}")
        return SearchPage(parse_each(self.name, data.get("results"), parse_work), len(cited))

    def citations(self, source_id: str, limit: int = 20) -> SearchPage:
        """The works citing ``source_id``, most relevant first as OpenAlex orders them."""
        check_query(source_id, limit)
        work_id = str(self._work(source_id, "id").get("id") or "").rsplit("/", 1)[-1]
        if not work_id:
            raise ConnectorError("openalex: the work has no id")
        response = self._http.get(
            API_URL, self._params(filter=f"cites:{work_id}", **{"per-page": limit})
        )
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"openalex: expected an object, got {type(data).__name__}")
        records = parse_each(self.name, data.get("results"), parse_work)
        meta = data.get("meta")
        return SearchPage(records, total_of(meta.get("count") if isinstance(meta, dict) else None))

    def _work(self, source_id: str, select: str) -> dict[str, Any]:
        key = source_id.strip()
        if key.lower().startswith("10."):
            key = f"doi:{key}"
        response = self._http.get(
            f"{API_URL}/{path_id(key)}", self._params(select=select), not_found_ok=True
        )
        if response.status_code == 404:
            raise PaperNotFoundError(f"openalex: no work {key!r}")
        data = json_body(self.name, response)
        if not isinstance(data, dict):
            raise ConnectorError(f"openalex: expected a work, got {type(data).__name__}")
        return data


def abstract_from_index(index: dict[str, list[int]] | None) -> str | None:
    """OpenAlex stores abstracts as ``{word: [positions]}``; this puts the words back in order."""
    if not index:
        return None
    positions = {pos: word for word, places in index.items() for pos in places}
    return " ".join(positions[i] for i in sorted(positions)) or None


def parse_work(work: dict[str, Any]) -> PaperRecord | None:
    """One OpenAlex work as a paper record, or ``None`` without an id or title."""
    openalex_url = str(work.get("id") or "")
    title = " ".join(str(work.get("title") or work.get("display_name") or "").split())
    if not openalex_url or not title:
        return None
    work_id = openalex_url.rsplit("/", 1)[-1]
    ids = work.get("ids") or {}
    external = {"openalex": work_id}
    if ids.get("pmid"):
        external["pmid"] = str(ids["pmid"]).rsplit("/", 1)[-1]
    doi = strip_doi(work.get("doi"))
    if doi and doi.lower().startswith("10.48550/arxiv."):
        external["arxiv"] = doi[len("10.48550/arxiv.") :]
    location = work.get("primary_location") or {}
    source = location.get("source") or {}
    best = work.get("best_oa_location") or {}
    year = work.get("publication_year")
    return PaperRecord(
        id=record_id("openalex", work_id),
        title=title,
        authors=[
            name
            for a in work.get("authorships") or []
            if (name := str((a.get("author") or {}).get("display_name") or "").strip())
        ],
        year=int(year) if isinstance(year, int) else None,
        doi=doi,
        abstract=abstract_from_index(work.get("abstract_inverted_index")),
        venue=source.get("display_name") or None,
        url=location.get("landing_page_url") or openalex_url,
        # the open-access copy first; the primary location's PDF only if it is open access itself
        pdf_url=best.get("pdf_url") or (location.get("is_oa") and location.get("pdf_url")) or None,
        external_ids=external,
        source="openalex",
        found_via="search",
    )
