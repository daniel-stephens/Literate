"""IEEE Xplore and Scopus (issue H2-3b) and the ACM skip; no network.

The success fixtures are synthetic, written from the documented response formats, because no valid
key is available to record real answers (see ``fixtures/README.md``); the error bodies are real.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

import httpx2
import pytest

from literate.connectors.base import (
    MAX_LIMIT,
    ConnectorError,
    HttpClient,
    available_connectors,
)
from literate.connectors.ieee import API_URL as IEEE_URL
from literate.connectors.ieee import IeeeConnector
from literate.connectors.scopus import PAGE_SIZE, ScopusConnector
from literate.core.paths import validate_id

FIXTURES = Path(__file__).parent / "fixtures"
KEY = "sEcReT-kEy-123"


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _json(name: str) -> Any:
    return json.loads(_text(name))


def _transport(
    handler: Callable[[httpx2.Request], httpx2.Response], seen: list[httpx2.Request]
) -> httpx2.MockTransport:
    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    return httpx2.MockTransport(record)


def _answer(data: Any, status: int = 200) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda request: httpx2.Response(status, json=data)


# ---- availability --------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "   "])
def test_keyed_connectors_are_skipped_without_their_key(value: str | None) -> None:
    env = {} if value is None else {"IEEE_API_KEY": value, "SCOPUS_API_KEY": value}
    ready, skipped = available_connectors(env=env)
    try:
        assert "ieee" not in ready and "scopus" not in ready and "acm" not in ready
        assert skipped["ieee"] == "IEEE_API_KEY is not set"
        assert skipped["scopus"] == "SCOPUS_API_KEY is not set"
        assert "no public search API" in skipped["acm"]
        assert set(ready) == {"arxiv", "pubmed", "openalex", "semantic_scholar", "crossref"}
    finally:
        for connector in ready.values():
            connector.close()


def test_keyed_connectors_are_built_with_their_key() -> None:
    ready, skipped = available_connectors(env={"IEEE_API_KEY": KEY, "SCOPUS_API_KEY": KEY})
    try:
        assert isinstance(ready["ieee"], IeeeConnector)
        assert isinstance(ready["scopus"], ScopusConnector)
        assert set(skipped) == {"acm"}
    finally:
        for connector in ready.values():
            connector.close()


@pytest.mark.parametrize("connector_class", [IeeeConnector, ScopusConnector])
def test_a_blank_key_is_refused(connector_class: type) -> None:
    with pytest.raises(ValueError, match="API key"):
        connector_class(api_key=" ")


# ---- IEEE ----------------------------------------------------------------------------------------


def test_ieee_search_parses_articles() -> None:
    seen: list[httpx2.Request] = []
    connector = IeeeConnector(KEY, transport=_transport(_answer(_json("ieee_search.json")), seen))
    papers = connector.search("long context reasoning", limit=2)
    (request,) = seen
    assert str(request.url).startswith(IEEE_URL)
    assert request.url.params["querytext"] == "long context reasoning"
    assert request.url.params["max_records"] == "2"
    assert request.url.params["apikey"] == KEY and request.url.params["format"] == "json"
    open_paper, locked = papers
    assert open_paper.id == "ieee-10000001" and validate_id(open_paper.id)
    assert open_paper.title == (
        "Synthetic Example: Evaluating Long-Context Reasoning in Language Models"
    )
    assert open_paper.authors == ["Ada Example", "Ben Sample"]
    assert open_paper.year == 2025 and open_paper.doi == "10.1109/SYNTH.2025.0000001"
    assert open_paper.abstract == (
        "A synthetic abstract written from the documented IEEE Xplore response format."
    )
    assert open_paper.venue == "2025 Synthetic Conference on Examples (SCE)"
    assert open_paper.url == "https://ieeexplore.ieee.org/document/10000001/"
    assert open_paper.pdf_url is not None and "arnumber=10000001" in open_paper.pdf_url
    assert open_paper.external_ids == {"ieee": "10000001"}
    assert open_paper.source == "ieee" and open_paper.found_via == "search"
    assert locked.year == 2024  # the year as a string is read too
    assert locked.pdf_url is None  # paywalled: no PDF link (SPEC §4)
    assert locked.abstract is None


def test_ieee_get_and_no_hits() -> None:
    seen: list[httpx2.Request] = []
    article = _json("ieee_search.json")["articles"][0]
    connector = IeeeConnector(KEY, transport=_transport(_answer({"articles": [article]}), seen))
    paper = connector.get("10000001")
    assert paper is not None and paper.id == "ieee-10000001"
    assert seen[0].url.params["article_number"] == "10000001"
    assert "querytext" not in seen[0].url.params
    with pytest.raises(ValueError, match="digits"):
        connector.get("abc")
    empty = IeeeConnector(KEY, transport=_transport(_answer({"total_records": 0}), []))
    assert empty.search("zzzz", 5) == [] and empty.get("1") is None


def test_ieee_rejected_key_is_reported_without_the_key() -> None:
    seen: list[httpx2.Request] = []
    body = _text("ieee_developer_inactive.html")
    connector = IeeeConnector(
        KEY, transport=_transport(lambda r: httpx2.Response(403, text=body), seen)
    )
    with pytest.raises(ConnectorError, match="ieee: HTTP 403") as caught:
        connector.search("x", 1)
    assert KEY not in str(caught.value)
    assert len(seen) == 1  # a refused key is not retried


@pytest.mark.parametrize("key", [KEY, "a+b/c=d e"])
def test_the_key_never_reaches_an_error_message_even_url_encoded(key: str) -> None:
    def leaky(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"cannot reach {request.url}", request=request)

    client = HttpClient(
        "ieee", transport=_transport(leaky, []), sleep=lambda s: None, secrets=(key,)
    )
    with pytest.raises(ConnectorError) as caught:
        client.get(IEEE_URL, {"apikey": key})
    message = str(caught.value)
    assert "***" in message
    for form in (key, quote(key, safe=""), quote_plus(key)):
        assert form not in message


def test_request_urls_are_not_logged_at_info() -> None:
    assert logging.getLogger("httpx2").getEffectiveLevel() >= logging.WARNING


def test_the_key_never_reaches_an_error_message() -> None:
    def leaky(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"cannot reach {request.url}", request=request)

    client = HttpClient(
        "ieee", transport=_transport(leaky, []), sleep=lambda s: None, secrets=(KEY,)
    )
    with pytest.raises(ConnectorError) as caught:
        client.get(IEEE_URL, {"apikey": KEY})
    assert KEY not in str(caught.value) and "***" in str(caught.value)


# ---- Scopus --------------------------------------------------------------------------------------


def test_scopus_search_parses_entries() -> None:
    seen: list[httpx2.Request] = []
    connector = ScopusConnector(
        KEY, transport=_transport(_answer(_json("scopus_search.json")), seen)
    )
    papers = connector.search("TITLE-ABS-KEY(long context reasoning)", limit=5)
    (request,) = seen
    assert request.headers["X-ELS-APIKey"] == KEY
    assert request.headers["Accept"] == "application/json"
    assert "apikey" not in request.url.params  # the key travels in the header only
    assert request.url.params["query"] == "TITLE-ABS-KEY(long context reasoning)"
    assert request.url.params["count"] == "5" and request.url.params["start"] == "0"
    first, second = papers
    assert first.id == "scopus-2-s2_0-85000000001" and validate_id(first.id)
    assert first.title.startswith("Synthetic example: long-context reasoning")
    assert first.authors == ["Example A."] and first.year == 2025
    assert first.doi == "10.1016/j.synth.2025.000001"
    assert first.venue == "Journal of Synthetic Examples"
    assert first.url is not None and first.url.startswith("https://www.scopus.com/inward/record")
    assert first.external_ids == {"scopus": "2-s2.0-85000000001", "pmid": "39000001"}
    assert first.abstract is None and first.pdf_url is None and first.source == "scopus"
    assert second.doi is None and second.authors == []
    assert second.url == "https://api.elsevier.com/content/abstract/scopus_id/85000000002"


def test_scopus_empty_result_set_is_no_papers() -> None:
    connector = ScopusConnector(KEY, transport=_transport(_answer(_json("scopus_empty.json")), []))
    assert connector.search("TITLE(zzzz)", 10) == []


def test_scopus_pages_past_the_page_size() -> None:
    entry = _json("scopus_search.json")["search-results"]["entry"][0]

    def page(request: httpx2.Request) -> httpx2.Response:
        start, count = int(request.url.params["start"]), int(request.url.params["count"])
        entries = [{**entry, "eid": f"2-s2.0-{start + i}"} for i in range(count)]
        results = {"opensearch:totalResults": "1000", "entry": entries}
        return httpx2.Response(200, json={"search-results": results})

    seen: list[httpx2.Request] = []
    connector = ScopusConnector(KEY, transport=_transport(page, seen))
    papers = connector.search("x", limit=60)
    assert [(r.url.params["start"], r.url.params["count"]) for r in seen] == [
        ("0", "25"),
        ("25", "25"),
        ("50", "10"),
    ]
    assert len(papers) == 60 and papers[-1].external_ids["scopus"] == "2-s2.0-59"
    assert PAGE_SIZE == 25


def test_scopus_stops_at_the_total() -> None:
    seen: list[httpx2.Request] = []
    connector = ScopusConnector(
        KEY, transport=_transport(_answer(_json("scopus_search.json")), seen)
    )
    assert len(connector.search("x", limit=MAX_LIMIT)) == 2
    assert len(seen) == 1  # fewer entries than asked for: no second page


@pytest.mark.parametrize(
    ("source_id", "query"),
    [
        ("2-s2.0-85000000001", "EID(2-s2.0-85000000001)"),
        ("10.1016/j.synth.2025.000001", 'DOI("10.1016/j.synth.2025.000001")'),
        ("https://doi.org/10.1016/j.synth.2025.000001", 'DOI("10.1016/j.synth.2025.000001")'),
        ("10.1002/(SICI)1097-4571(199806)49:8", 'DOI("10.1002/(SICI)1097-4571(199806)49:8")'),
    ],
)
def test_scopus_get_by_eid_or_doi(source_id: str, query: str) -> None:
    seen: list[httpx2.Request] = []
    connector = ScopusConnector(
        KEY, transport=_transport(_answer(_json("scopus_search.json")), seen)
    )
    paper = connector.get(source_id)
    assert paper is not None and seen[0].url.params["query"] == query
    assert seen[0].url.params["count"] == "1"


def test_scopus_get_refuses_other_ids_and_finds_nothing() -> None:
    connector = ScopusConnector(KEY, transport=_transport(_answer(_json("scopus_empty.json")), []))
    for bad in ("85000000001", "https://example.com/x", 'doi:10.1/"x"'):
        with pytest.raises(ValueError, match="EID"):
            connector.get(bad)
    assert connector.get("2-s2.0-1") is None


def test_scopus_rejected_key_is_reported() -> None:
    seen: list[httpx2.Request] = []
    body = _json("scopus_invalid_key.json")
    connector = ScopusConnector(KEY, transport=_transport(_answer(body, 401), seen))
    with pytest.raises(ConnectorError, match="scopus: HTTP 401") as caught:
        connector.search("x", 1)
    assert KEY not in str(caught.value) and len(seen) == 1


# ---- shared behaviour ----------------------------------------------------------------------------


@pytest.mark.parametrize("connector_class", [IeeeConnector, ScopusConnector])
@pytest.mark.parametrize(("query", "limit"), [("", 5), ("  ", 5), ("x", 0), ("x", MAX_LIMIT + 1)])
def test_bad_queries_send_nothing(connector_class: type, query: str, limit: int) -> None:
    seen: list[httpx2.Request] = []
    connector = connector_class(KEY, transport=_transport(_answer({}), seen))
    with pytest.raises(ValueError):
        connector.search(query, limit)
    assert seen == []


@pytest.mark.parametrize("connector_class", [IeeeConnector, ScopusConnector])
@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json=[1]),
        httpx2.Response(200, json={"articles": "x", "search-results": {"entry": "x"}}),
        httpx2.Response(200, json={"articles": [1], "search-results": {"entry": [1]}}),
        httpx2.Response(
            200,
            json={
                "articles": [{"article_number": "1", "title": "T", "authors": {"authors": [1]}}],
                "search-results": {"entry": [{"eid": "2-s2.0-1", "dc:title": "T", "link": 5}]},
            },
        ),
    ],
)
def test_unreadable_answers_name_the_connector(
    connector_class: type, answer: httpx2.Response
) -> None:
    connector = connector_class(KEY, transport=_transport(lambda r: answer, []))
    with pytest.raises(ConnectorError, match=connector.name):
        connector.search("x", 1)


@pytest.mark.parametrize("connector_class", [IeeeConnector, ScopusConnector])
def test_connectors_close_their_client(connector_class: type) -> None:
    with connector_class(KEY, transport=_transport(_answer({}), [])) as connector:
        pass
    with pytest.raises(RuntimeError):  # a closed httpx client refuses requests
        connector.search("x", 1)
