"""PubMed through NCBI E-utilities: ESearch for ids, then EFetch for the records (SPEC §3.6).

Ported from the prototype's ``documents/services/api_clients/pubmed_client.py``: the same two-step
search and XML parsing, returning :class:`PaperRecord`s and raising :class:`ConnectorError` instead
of returning empty lists on failure. ``PUBMED_API_KEY`` is optional (it raises NCBI's rate limit).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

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

BASE_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


class PubmedConnector:
    """Search PubMed; an API key is optional."""

    name = "pubmed"

    def __init__(
        self, api_key: str | None = None, transport: httpx2.BaseTransport | None = None
    ) -> None:
        """``transport`` replaces the network (tests replay recorded answers through it)."""
        self._key = api_key or None
        self._http = HttpClient(self.name, transport=transport)

    def _params(self, **params: Any) -> dict[str, Any]:
        return {**params, "api_key": self._key} if self._key else params

    def close(self) -> None:
        """Release the connection pool."""
        self._http.close()

    def __enter__(self) -> PubmedConnector:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Papers matching ``query`` (PubMed search syntax)."""
        return self.search_page(query, limit).records

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the total hit count."""
        check_query(query, limit)
        response = self._http.get(
            f"{BASE_URL}/esearch.fcgi",
            params=self._params(db="pubmed", term=query, retmax=limit, retmode="json"),
        )
        try:
            result = response.json()["esearchresult"]
            ids = result["idlist"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ConnectorError(f"pubmed: unexpected ESearch answer: {exc}") from exc
        if not isinstance(ids, list):
            raise ConnectorError(
                f"pubmed: unexpected ESearch answer: idlist is {type(ids).__name__}"
            )
        records = self._fetch([str(i) for i in ids]) if ids else []
        return SearchPage(records, total_of(result.get("count")))

    def get(self, source_id: str) -> PaperRecord | None:
        """One paper by PMID."""
        if not source_id.strip().isdigit():
            raise ValueError(f"a PMID is digits only, got {source_id!r}")
        papers = self._fetch([source_id.strip()])
        return papers[0] if papers else None

    def _fetch(self, pmids: list[str]) -> list[PaperRecord]:
        response = self._http.get(
            f"{BASE_URL}/efetch.fcgi",
            params=self._params(db="pubmed", id=",".join(pmids), retmode="xml"),
        )
        return parse_articles(response.text)


def parse_articles(text: str) -> list[PaperRecord]:
    """The articles of an EFetch answer as paper records.

    Raises:
        ConnectorError: the text is not a PubMed article set.
    """
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ConnectorError(f"pubmed: the answer is not XML: {exc}") from exc
    if root.tag != "PubmedArticleSet":
        raise ConnectorError(f"pubmed: expected a PubmedArticleSet, got <{root.tag}>")
    papers = []
    for article in root.findall("PubmedArticle"):
        paper = _article(article)
        if paper is not None:
            papers.append(paper)
    return papers


def _text(node: ET.Element | None) -> str:
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _article(article: ET.Element) -> PaperRecord | None:
    pmid = _text(article.find("MedlineCitation/PMID"))
    info = article.find("MedlineCitation/Article")
    title = _text(info.find("ArticleTitle")) if info is not None else ""
    if not pmid or info is None or not title:
        return None
    parts = []
    for part in info.findall("Abstract/AbstractText"):
        label = part.get("Label")
        body = _text(part)
        parts.append(f"{label}: {body}" if label else body)
    authors = []
    for author in info.findall("AuthorList/Author"):
        last, first = _text(author.find("LastName")), _text(author.find("ForeName"))
        name = f"{first} {last}".strip() or _text(author.find("CollectiveName"))
        if name:
            authors.append(name)
    year_text = (
        _text(info.find("Journal/JournalIssue/PubDate/Year"))
        or _text(info.find("Journal/JournalIssue/PubDate/MedlineDate"))[:4]
    )
    ids = {
        node.get("IdType", ""): _text(node)
        for node in article.findall("PubmedData/ArticleIdList/ArticleId")
    }
    pmc = ids.get("pmc", "")
    return PaperRecord(
        id=record_id("pubmed", pmid),
        title=title,
        authors=authors,
        year=int(year_text) if year_text.isdigit() else None,
        doi=ids.get("doi") or None,
        abstract=" ".join(parts) or None,
        venue=_text(info.find("Journal/Title")) or None,
        url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        pdf_url=f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmc}/pdf/" if pmc else None,
        external_ids={"pmid": pmid, **({"pmc": pmc} if pmc else {})},
        source="pubmed",
        found_via="search",
    )
