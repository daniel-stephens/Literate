"""Connectors replaying responses recorded from the real APIs (issue H2-2); never the network."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

from literate.connectors import base
from literate.connectors.arxiv import API_URL, ArxivConnector, parse_feed
from literate.connectors.base import (
    MAX_LIMIT,
    Connector,
    ConnectorError,
    ConnectorUnavailableError,
    HttpClient,
    available_connectors,
    record_id,
)
from literate.connectors.pubmed import BASE_URL, PubmedConnector, parse_articles
from literate.core.paths import validate_id

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _transport(
    handler: Callable[[httpx2.Request], httpx2.Response], seen: list[httpx2.Request]
) -> httpx2.MockTransport:
    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    return httpx2.MockTransport(record)


# ---- arXiv ---------------------------------------------------------------------------------------


def test_arxiv_search_parses_the_recorded_feed() -> None:
    seen: list[httpx2.Request] = []
    feed = _fixture("arxiv_search.xml")
    connector = ArxivConnector(
        transport=_transport(lambda r: httpx2.Response(200, text=feed), seen)
    )
    papers = connector.search('all:"long context" AND all:reasoning', limit=3)
    (request,) = seen
    assert str(request.url).startswith(API_URL)
    assert request.url.params["search_query"] == 'all:"long context" AND all:reasoning'
    assert request.url.params["max_results"] == "3"
    assert len(papers) == 3
    first = papers[0]
    assert first.title == "PERK: Long-Context Reasoning as Test-Time Learning"
    assert first.id == "arxiv-2507_06415" and validate_id(first.id)
    assert first.external_ids == {"arxiv": "2507.06415"}
    assert first.url == "https://arxiv.org/abs/2507.06415"
    assert first.pdf_url == "https://arxiv.org/pdf/2507.06415v3"
    assert first.authors and all(a.strip() == a and a for a in first.authors)
    assert first.year is not None and 2000 <= first.year <= 2030
    assert first.abstract is not None and first.abstract.startswith("Long-context reasoning")
    assert "\n" not in first.abstract  # whitespace collapsed
    assert first.source == "arxiv" and first.found_via == "search"


def test_arxiv_get_and_empty_feed() -> None:
    seen: list[httpx2.Request] = []
    feed = _fixture("arxiv_search.xml")
    connector = ArxivConnector(
        transport=_transport(lambda r: httpx2.Response(200, text=feed), seen)
    )
    paper = connector.get("2507.06415v3")
    assert paper is not None and paper.id == "arxiv-2507_06415"
    assert seen[0].url.params["id_list"] == "2507.06415v3"
    empty = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    none = ArxivConnector(transport=_transport(lambda r: httpx2.Response(200, text=empty), seen))
    assert none.get("9999.99999") is None and none.search("x", 1) == []
    with pytest.raises(ValueError):
        none.get("  ")


def test_arxiv_error_entry_is_not_a_paper() -> None:
    feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/api/errors#x</id>'
        "<title>Error</title><summary>incorrect id format</summary></entry></feed>"
    )
    assert parse_feed(feed) == []


def test_arxiv_doi_and_journal_ref() -> None:
    feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
        "<entry><id>http://arxiv.org/abs/2101.00001v2</id><title>A  paper</title>"
        "<published>2021-01-01T00:00:00Z</published>"
        "<arxiv:doi>10.1000/xyz.1</arxiv:doi>"
        "<arxiv:journal_ref>J. Test 1 (2021)</arxiv:journal_ref>"
        "</entry></feed>"
    )
    (paper,) = parse_feed(feed)
    assert paper.doi == "10.1000/xyz.1" and paper.venue == "J. Test 1 (2021)"
    assert paper.title == "A paper" and paper.year == 2021
    assert paper.pdf_url == "https://arxiv.org/pdf/2101.00001"  # no pdf link: built from the id


@pytest.mark.parametrize("text", ["not xml", "<html><body>Rate limited</body></html>"])
def test_arxiv_unreadable_answer(text: str) -> None:
    with pytest.raises(ConnectorError, match="arxiv"):
        parse_feed(text)


# ---- PubMed --------------------------------------------------------------------------------------


def _pubmed_handler(request: httpx2.Request) -> httpx2.Response:
    if request.url.path.endswith("esearch.fcgi"):
        return httpx2.Response(200, text=_fixture("pubmed_esearch.json"))
    return httpx2.Response(200, text=_fixture("pubmed_efetch.xml"))


def test_pubmed_search_parses_the_recorded_records() -> None:
    seen: list[httpx2.Request] = []
    connector = PubmedConnector(transport=_transport(_pubmed_handler, seen))
    papers = connector.search("large language model evaluation", limit=3)
    search, fetch = seen
    assert str(search.url).startswith(f"{BASE_URL}/esearch.fcgi")
    assert search.url.params["term"] == "large language model evaluation"
    assert search.url.params["retmax"] == "3" and "api_key" not in search.url.params
    assert fetch.url.params["id"] == "42895273,42895113,42894948"
    assert [p.id for p in papers] == ["pubmed-42895273", "pubmed-42895113", "pubmed-42894948"]
    first = papers[0]
    assert first.doi == "10.7189/jogh.16.04297" and first.year == 2026
    assert first.venue == "Journal of global health"
    assert first.abstract is not None and first.abstract.startswith("BACKGROUND: ")
    assert "METHODS: " in first.abstract
    assert first.external_ids["pmid"] == "42895273"
    assert first.url == "https://pubmed.ncbi.nlm.nih.gov/42895273/"
    assert first.authors and first.source == "pubmed"


def test_pubmed_key_get_and_no_hits() -> None:
    seen: list[httpx2.Request] = []
    connector = PubmedConnector(api_key="k3y", transport=_transport(_pubmed_handler, seen))
    paper = connector.get("42895273")
    assert paper is not None and paper.id == "pubmed-42895273"
    assert seen[0].url.params["api_key"] == "k3y"
    with pytest.raises(ValueError, match="digits"):
        connector.get("abc")

    def nothing(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"esearchresult": {"idlist": []}})

    empty = PubmedConnector(transport=_transport(nothing, seen))
    assert empty.search("zzzz", 5) == []


def test_pubmed_pmc_id_and_medline_date() -> None:
    xml = (
        "<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID><Article>"
        "<Journal><JournalIssue><PubDate><MedlineDate>1998 Dec-1999 Jan</MedlineDate></PubDate>"
        "</JournalIssue></Journal><ArticleTitle>Title</ArticleTitle>"
        "<AuthorList><Author><CollectiveName>The Group</CollectiveName></Author></AuthorList>"
        "</Article></MedlineCitation><PubmedData><ArticleIdList>"
        '<ArticleId IdType="pubmed">123</ArticleId><ArticleId IdType="pmc">PMC456</ArticleId>'
        "</ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>"
    )
    (paper,) = parse_articles(xml)
    assert paper.year == 1998 and paper.doi is None and paper.abstract is None
    assert paper.external_ids == {"pmid": "123", "pmc": "PMC456"}
    assert paper.pdf_url == "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC456/pdf/"
    assert paper.authors == ["The Group"]


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json={"unexpected": True}),
        httpx2.Response(200, json={"esearchresult": {"idlist": "123"}}),
        httpx2.Response(200, json={"esearchresult": {"idlist": {"a": "1"}}}),
    ],
)
def test_pubmed_unreadable_search(answer: httpx2.Response) -> None:
    connector = PubmedConnector(transport=_transport(lambda r: answer, []))
    with pytest.raises(ConnectorError, match="pubmed"):
        connector.search("x", 1)


def test_pubmed_unreadable_records() -> None:
    with pytest.raises(ConnectorError, match="pubmed"):
        parse_articles("<html/>")
    with pytest.raises(ConnectorError, match="pubmed"):
        parse_articles("not xml")
    assert parse_articles("<PubmedArticleSet/>") == []


# ---- shared behaviour ----------------------------------------------------------------------------


@pytest.mark.parametrize("connector_class", [ArxivConnector, PubmedConnector])
@pytest.mark.parametrize(("query", "limit"), [("", 5), ("   ", 5), ("x", 0), ("x", MAX_LIMIT + 1)])
def test_bad_queries_send_nothing(connector_class: type, query: str, limit: int) -> None:
    seen: list[httpx2.Request] = []
    connector = connector_class(transport=_transport(lambda r: httpx2.Response(200), seen))
    with pytest.raises(ValueError):
        connector.search(query, limit)
    assert seen == []


def test_retries_on_429_and_5xx_then_succeeds() -> None:
    answers = [httpx2.Response(429), httpx2.Response(503), httpx2.Response(200, text="ok")]
    seen: list[httpx2.Request] = []
    sleeps: list[float] = []
    client = HttpClient(
        "test",
        transport=_transport(lambda r: answers[len(seen) - 1], seen),
        sleep=sleeps.append,
        backoff=0.5,
    )
    assert client.get("https://example.test/x").text == "ok"
    assert len(seen) == 3 and sleeps == [0.5, 1.0]


def test_gives_up_after_retries_and_does_not_retry_other_4xx() -> None:
    seen: list[httpx2.Request] = []
    always_busy = HttpClient(
        "test",
        transport=_transport(lambda r: httpx2.Response(500), seen),
        retries=2,
        sleep=lambda s: None,
    )
    with pytest.raises(ConnectorError, match="test: HTTP 500 .* after 3 attempts"):
        always_busy.get("https://example.test/x")
    assert len(seen) == 3
    seen.clear()
    missing = HttpClient(
        "test", transport=_transport(lambda r: httpx2.Response(404), seen), sleep=lambda s: None
    )
    with pytest.raises(ConnectorError, match="test: HTTP 404"):
        missing.get("https://example.test/x")
    assert len(seen) == 1


def test_timeouts_are_retried_then_reported() -> None:
    def timeout(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    client = HttpClient("test", transport=_transport(timeout, []), retries=1, sleep=lambda s: None)
    with pytest.raises(ConnectorError, match="ReadTimeout"):
        client.get("https://example.test/x")


def test_available_connectors() -> None:
    ready, skipped = available_connectors(env={})
    assert {"arxiv", "pubmed"} <= set(ready) and set(skipped) == {"ieee", "acm", "scopus"}
    assert all(isinstance(c, Connector) for c in ready.values())
    for connector in ready.values():
        connector.close()


def test_available_connectors_skips_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def keyed(env: object, transport: object) -> Connector:
        raise ConnectorUnavailableError("KEYED_API_KEY is not set")

    monkeypatch.setitem(base.FACTORIES, "keyed", keyed)
    ready, skipped = available_connectors(env={})
    try:
        assert "keyed" not in ready and skipped["keyed"] == "KEYED_API_KEY is not set"
        assert {"arxiv", "pubmed"} <= set(ready)
    finally:
        for connector in ready.values():
            connector.close()


@pytest.mark.parametrize("connector_class", [ArxivConnector, PubmedConnector])
def test_connectors_close_their_client(connector_class: type) -> None:
    with connector_class(transport=_transport(lambda r: httpx2.Response(200), [])) as connector:
        pass
    with pytest.raises(RuntimeError):  # a closed httpx client refuses requests
        connector.search("x", 1)


def test_record_ids_are_safe() -> None:
    assert record_id("arxiv", "hep-th/9901001v1") == "arxiv-hep-th_9901001v1"
    assert validate_id(record_id("x", "a" * 300))


class _Clock:
    """A fake monotonic clock that only moves when the client sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _paced(connector: str, clock: _Clock, seen: list[httpx2.Request]) -> HttpClient:
    return HttpClient(
        connector,
        transport=_transport(lambda r: httpx2.Response(200, text="ok"), seen),
        sleep=clock.sleep,
        clock=clock,
        min_interval=3.0,
    )


def test_requests_to_one_connector_are_spaced_across_its_clients() -> None:
    clock = _Clock()
    seen: list[httpx2.Request] = []
    first, second = _paced("paced-a", clock, seen), _paced("paced-a", clock, seen)
    first.get("https://example.test/1")
    clock.now += 1.0  # one second of other work
    second.get("https://example.test/2")
    assert len(seen) == 2 and clock.sleeps == [2.0]
    clock.now += 10.0  # long enough: no wait
    first.get("https://example.test/3")
    assert clock.sleeps == [2.0]


def test_pacing_is_per_connector() -> None:
    clock = _Clock()
    seen: list[httpx2.Request] = []
    _paced("paced-b", clock, seen).get("https://example.test/1")
    _paced("paced-c", clock, seen).get("https://example.test/2")
    assert len(seen) == 2 and clock.sleeps == []


def test_retries_are_paced_and_retry_after_wins_when_longer() -> None:
    clock = _Clock()
    seen: list[httpx2.Request] = []
    answers = [
        httpx2.Response(429),
        httpx2.Response(429, headers={"Retry-After": "20"}),
        httpx2.Response(200, text="ok"),
    ]
    client = HttpClient(
        "paced-d",
        transport=_transport(lambda r: answers[len(seen) - 1], seen),
        sleep=clock.sleep,
        clock=clock,
        backoff=3.0,
        min_interval=5.0,
    )
    assert client.get("https://example.test/x").text == "ok"
    # backoff 3 s, then pacing tops it up to 5 s; then Retry-After 20 s beats the 6 s backoff
    assert clock.sleeps == [3.0, 2.0, 20.0]


@pytest.mark.arxiv_pacing
def test_arxiv_is_paced_and_retries_a_429_patiently() -> None:
    clock = _Clock()
    seen: list[httpx2.Request] = []
    connector = ArxivConnector(
        transport=_transport(lambda r: httpx2.Response(429), seen),
        sleep=clock.sleep,
        clock=clock,
    )
    with pytest.raises(ConnectorError, match="arxiv: HTTP 429 .* after 5 attempts"):
        connector.search("all:x", 1)
    # 3, 6, 12 and 24 s of backoff; each is longer than the 3 s pacing, so pacing adds nothing
    assert len(seen) == 5 and clock.sleeps == [3.0, 6.0, 12.0, 24.0]
    clock.now += 1.0  # the next search waits out the rest of the 3 s since the last request
    with pytest.raises(ConnectorError):
        connector.search("all:x", 1)
    assert clock.sleeps[4] == 2.0
