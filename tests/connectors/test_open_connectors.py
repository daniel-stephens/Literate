"""OpenAlex, Semantic Scholar and Crossref replaying recorded answers (issue H2-3a); no network."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest

from literate.connectors import base
from literate.connectors.base import (
    MAX_LIMIT,
    Connector,
    ConnectorError,
    available_connectors,
    strip_doi,
)
from literate.connectors.crossref import CrossrefConnector, plain_abstract
from literate.connectors.openalex import OpenAlexConnector, abstract_from_index
from literate.connectors.semantic_scholar import SemanticScholarConnector
from literate.core.paths import validate_id

FIXTURES = Path(__file__).parent / "fixtures"


def _json(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _transport(
    handler: Callable[[httpx2.Request], httpx2.Response], seen: list[httpx2.Request]
) -> httpx2.MockTransport:
    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    return httpx2.MockTransport(record)


def _answer(data: Any, status: int = 200) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda request: httpx2.Response(status, json=data)


# ---- OpenAlex ------------------------------------------------------------------------------------


def test_openalex_search_parses_the_recorded_works() -> None:
    seen: list[httpx2.Request] = []
    connector = OpenAlexConnector(
        email="me@example.org",
        transport=_transport(_answer(_json("openalex_search.json")), seen),
    )
    papers = connector.search("long context reasoning", limit=3)
    (request,) = seen
    assert request.url.path == "/works"
    assert request.url.params["search"] == "long context reasoning"
    assert request.url.params["per-page"] == "3"
    assert request.url.params["mailto"] == "me@example.org"
    assert [p.id for p in papers] == [
        "openalex-W4406880071",
        "openalex-W4407358781",
        "openalex-W7163653591",
    ]
    first = papers[0]
    assert first.title.startswith("LongReason: A Synthetic Long-Context Reasoning Benchmark")
    assert first.authors[0] == "Zhan Ling" and first.year == 2025
    assert first.doi == "10.48550/arxiv.2501.15089"  # no https://doi.org/ prefix
    assert first.external_ids == {"openalex": "W4406880071", "arxiv": "2501.15089"}
    assert first.abstract is not None
    assert first.abstract.startswith("Large language models (LLMs) have demonstrated")
    assert first.venue == "arXiv (Cornell University)"
    assert first.url == "http://arxiv.org/abs/2501.15089"
    assert first.pdf_url == "https://arxiv.org/pdf/2501.15089"
    assert first.source == "openalex" and validate_id(first.id)
    assert papers[2].external_ids == {"openalex": "W7163653591"}  # a DOI that is not arXiv's


def test_openalex_without_email_sends_no_mailto() -> None:
    seen: list[httpx2.Request] = []
    connector = OpenAlexConnector(transport=_transport(_answer({"results": []}), seen))
    assert connector.search("x", 1) == []
    assert "mailto" not in seen[0].url.params


def test_openalex_get_by_id_and_doi() -> None:
    work = _json("openalex_search.json")["results"][0]
    seen: list[httpx2.Request] = []
    connector = OpenAlexConnector(transport=_transport(_answer(work), seen))
    paper = connector.get("W4406880071")
    assert paper is not None and paper.id == "openalex-W4406880071"
    assert seen[-1].url.path == "/works/W4406880071"
    assert connector.get("10.48550/arXiv.2501.15089") is not None
    assert seen[-1].url.path == "/works/doi:10.48550/arXiv.2501.15089"
    with pytest.raises(ValueError):
        connector.get(" ")


def test_openalex_pmid_and_pdf_from_the_best_oa_location() -> None:
    work = {
        "id": "https://openalex.org/W1",
        "title": "T",
        "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/12345"},
        "primary_location": {"landing_page_url": "https://journal.example/1"},
        "best_oa_location": {"pdf_url": "https://repo.example/1.pdf"},
        "abstract_inverted_index": None,
    }
    connector = OpenAlexConnector(transport=_transport(_answer({"results": [work]}), []))
    (paper,) = connector.search("x", 1)
    assert paper.external_ids == {"openalex": "W1", "pmid": "12345"}
    assert paper.pdf_url == "https://repo.example/1.pdf" and paper.abstract is None
    assert paper.doi is None and paper.year is None and paper.venue is None


def test_abstract_from_index_puts_words_in_order() -> None:
    assert abstract_from_index({"world": [1], "hello": [0, 2]}) == "hello world hello"
    assert abstract_from_index({}) is None and abstract_from_index(None) is None


# ---- Semantic Scholar ----------------------------------------------------------------------------


def test_semantic_scholar_search_parses_the_recorded_papers() -> None:
    seen: list[httpx2.Request] = []
    connector = SemanticScholarConnector(
        transport=_transport(_answer(_json("s2_search.json")), seen)
    )
    papers = connector.search("long context reasoning evaluation", limit=3)
    (request,) = seen
    assert request.url.path == "/graph/v1/paper/search"
    assert request.url.params["query"] == "long context reasoning evaluation"
    assert request.url.params["limit"] == "3"
    assert "x-api-key" not in request.headers
    assert len(papers) == 3
    first = papers[0]
    assert first.id == "semantic_scholar-b47507f12a8b7d26f78a484e32a08d61d3f87358"
    assert first.title.startswith("BABILong: Testing the Limits of LLMs")
    assert first.authors[0] == "Yuri Kuratov" and first.year == 2024
    assert first.doi == "10.48550/arXiv.2406.10149"
    assert first.external_ids["arxiv"] == "2406.10149"
    assert first.external_ids["s2"] == "b47507f12a8b7d26f78a484e32a08d61d3f87358"
    assert first.venue == "Neural Information Processing Systems"
    assert first.abstract is not None and first.abstract.startswith("In recent years")
    assert first.pdf_url is None  # the recorded openAccessPdf url is empty
    assert first.url is not None and first.source == "semantic_scholar"


def test_semantic_scholar_key_header_get_and_no_hits() -> None:
    paper = _json("s2_search.json")["data"][0]
    seen: list[httpx2.Request] = []
    connector = SemanticScholarConnector(api_key="k3y", transport=_transport(_answer(paper), seen))
    got = connector.get("DOI:10.48550/arXiv.2406.10149")
    assert got is not None and got.external_ids["arxiv"] == "2406.10149"
    assert seen[0].headers["x-api-key"] == "k3y"
    assert seen[0].url.path == "/graph/v1/paper/DOI:10.48550/arXiv.2406.10149"
    empty = SemanticScholarConnector(transport=_transport(_answer({"total": 0, "offset": 0}), []))
    assert empty.search("zzzz", 5) == []
    with pytest.raises(ValueError):
        connector.get("")


def test_semantic_scholar_recorded_429_is_retried() -> None:
    answers = [
        httpx2.Response(429, json=_json("s2_rate_limited.json")),
        httpx2.Response(200, json=_json("s2_search.json")),
    ]
    seen: list[httpx2.Request] = []
    connector = SemanticScholarConnector(
        transport=_transport(lambda r: answers[len(seen) - 1], seen)
    )
    connector._http._sleep = lambda seconds: None  # no real waiting in a unit test
    assert len(connector.search("x", 3)) == 3
    assert len(seen) == 2


# ---- Crossref ------------------------------------------------------------------------------------


def test_crossref_search_parses_the_recorded_items() -> None:
    seen: list[httpx2.Request] = []
    connector = CrossrefConnector(
        email="me@example.org",
        transport=_transport(_answer(_json("crossref_search.json")), seen),
    )
    papers = connector.search("long context reasoning", limit=3)
    (request,) = seen
    assert request.url.path == "/works"
    assert request.url.params["query"] == "long context reasoning"
    assert request.url.params["rows"] == "3" and request.url.params["mailto"] == "me@example.org"
    assert [p.doi for p in papers] == [
        "10.31237/osf.io/efw56_v1",
        "10.70675/35354b1fzad3bz42edzb474z6cf1067d0599",
        "10.1007/978-3-032-20897-2_43",
    ]
    first = papers[0]
    assert first.id == "crossref-10_31237_osf_io_efw56_v1" and validate_id(first.id)
    assert first.year == 2026  # from issued
    assert first.abstract is not None and first.abstract.startswith("In the rapidly evolving")
    assert "<" not in first.abstract  # JATS tags stripped
    assert papers[1].year is None  # issued has no date parts
    third = papers[2]
    assert third.venue == "Lecture Notes in Networks and Systems"
    assert third.authors[:2] == ["Yuhi Matsuzaki", "Yutaro Hirao"]
    assert third.pdf_url is None  # the only link is not marked application/pdf
    assert third.external_ids == {"doi": "10.1007/978-3-032-20897-2_43"}


def test_crossref_get_by_doi() -> None:
    item = _json("crossref_search.json")["message"]["items"][2]
    seen: list[httpx2.Request] = []
    connector = CrossrefConnector(transport=_transport(_answer({"message": item}), seen))
    paper = connector.get("https://doi.org/10.1007/978-3-032-20897-2_43")
    assert paper is not None and paper.doi == "10.1007/978-3-032-20897-2_43"
    assert seen[0].url.path == "/works/10.1007/978-3-032-20897-2_43"
    assert "mailto" not in seen[0].url.params
    with pytest.raises(ValueError):
        connector.get("doi:")


def test_plain_abstract_strips_jats() -> None:
    jats = (
        "<jats:title>Abstract</jats:title>"
        "<jats:p>Models &amp; <jats:italic>long</jats:italic> text.</jats:p>"
    )
    assert plain_abstract(jats) == "Models & long text."
    assert plain_abstract(None) is None and plain_abstract("") is None


# ---- shared behaviour ----------------------------------------------------------------------------

NEW = [OpenAlexConnector, SemanticScholarConnector, CrossrefConnector]


@pytest.mark.parametrize("connector_class", NEW)
@pytest.mark.parametrize(("query", "limit"), [("", 5), ("  ", 5), ("x", 0), ("x", MAX_LIMIT + 1)])
def test_bad_queries_send_nothing(connector_class: type, query: str, limit: int) -> None:
    seen: list[httpx2.Request] = []
    connector = connector_class(transport=_transport(_answer({}), seen))
    with pytest.raises(ValueError):
        connector.search(query, limit)
    assert seen == []


@pytest.mark.parametrize("connector_class", NEW)
@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json=[1, 2]),
        httpx2.Response(200, json={"results": "x", "data": "x", "message": {"items": "x"}}),
        httpx2.Response(200, json={"results": [1], "data": [1], "message": {"items": [1]}}),
        httpx2.Response(
            200,
            json={
                "results": [{"id": "W1", "title": "T", "authorships": ["not an object"]}],
                "data": [{"paperId": "p", "title": "T", "authors": ["not an object"]}],
                "message": {"items": [{"DOI": "10.1/x", "title": ["T"], "author": ["x"]}]},
            },
        ),
    ],
)
def test_unreadable_answers_name_the_connector(
    connector_class: type, answer: httpx2.Response
) -> None:
    connector = connector_class(transport=_transport(lambda r: answer, []))
    with pytest.raises(ConnectorError, match=connector.name):
        connector.search("x", 1)


@pytest.mark.parametrize("connector_class", NEW)
def test_get_of_an_unknown_id_is_none(connector_class: type) -> None:
    connector = connector_class(transport=_transport(_answer({"error": "nope"}, 404), []))
    assert connector.get("10.1/missing") is None


@pytest.mark.parametrize("connector_class", NEW)
def test_connectors_close_their_client(connector_class: type) -> None:
    with connector_class(transport=_transport(_answer({}), [])) as connector:
        pass
    with pytest.raises(RuntimeError):  # a closed httpx client refuses requests
        connector.search("x", 1)


def test_available_connectors_lists_all_five_without_keys() -> None:
    ready, skipped = available_connectors(env={})
    try:
        assert list(ready) == ["arxiv", "pubmed", "openalex", "semantic_scholar", "crossref"]
        assert set(skipped) == {"ieee", "acm", "scopus"} and all(
            isinstance(c, Connector) for c in ready.values()
        )
    finally:
        for connector in ready.values():
            connector.close()


def test_available_connectors_closes_what_it_built_when_a_factory_breaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[str] = []

    class Built:
        name = "built"

        def close(self) -> None:
            closed.append(self.name)

    def broken(env: object, transport: object) -> Connector:
        raise RuntimeError("bad configuration")

    monkeypatch.setattr(base, "FACTORIES", {"built": lambda e, t: Built(), "broken": broken})
    with pytest.raises(RuntimeError, match="bad configuration"):
        available_connectors(env={})
    assert closed == ["built"]


@pytest.mark.parametrize(
    ("value", "doi"),
    [
        ("https://doi.org/10.1/X", "10.1/X"),
        ("http://dx.doi.org/10.1/x", "10.1/x"),
        ("DOI:10.1/x", "10.1/x"),
        (" 10.1/x ", "10.1/x"),
        ("", None),
        (None, None),
        ("https://doi.org/", None),
    ],
)
def test_strip_doi(value: str | None, doi: str | None) -> None:
    assert strip_doi(value) == doi


# ---- PR #54 round 1 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("primary", "best", "pdf"),
    [
        ({"is_oa": False, "pdf_url": "https://publisher.example/paywalled.pdf"}, {}, None),
        (
            {"is_oa": True, "pdf_url": "https://publisher.example/open.pdf"},
            {},
            "https://publisher.example/open.pdf",
        ),
        (
            {"is_oa": False, "pdf_url": "https://publisher.example/paywalled.pdf"},
            {"pdf_url": "https://repo.example/open.pdf"},
            "https://repo.example/open.pdf",
        ),
    ],
)
def test_openalex_pdf_is_only_an_open_access_copy(
    primary: dict[str, Any], best: dict[str, Any], pdf: str | None
) -> None:
    work = {"id": "https://openalex.org/W1", "title": "T", "primary_location": primary}
    connector = OpenAlexConnector(
        transport=_transport(_answer({"results": [{**work, "best_oa_location": best}]}), [])
    )
    (paper,) = connector.search("x", 1)
    assert paper.pdf_url == pdf


@pytest.mark.parametrize(
    "source_id",
    ["ARXIV:2406.10149", "b47507f12a8b7d26f78a484e32a08d61d3f87358", "PMID:39000001"],
)
def test_semantic_scholar_get_by_other_ids(source_id: str) -> None:
    seen: list[httpx2.Request] = []
    paper = _json("s2_search.json")["data"][0]
    connector = SemanticScholarConnector(transport=_transport(_answer(paper), seen))
    assert connector.get(source_id) is not None
    assert seen[0].url.path == f"/graph/v1/paper/{source_id}"


@pytest.mark.parametrize("connector_class", NEW)
@pytest.mark.parametrize("source_id", ["../authors/A1", "W1/../../x", "10.1/./x"])
def test_get_refuses_dot_segments(connector_class: type, source_id: str) -> None:
    seen: list[httpx2.Request] = []
    connector = connector_class(transport=_transport(_answer({}), seen))
    with pytest.raises(ValueError, match="path segments"):
        connector.get(source_id)
    assert seen == []


def test_path_id_quotes_but_keeps_doi_slashes() -> None:
    assert base.path_id(" 10.1000/a b?c#d ") == "10.1000/a%20b%3Fc%23d"
    assert base.path_id("DOI:10.1/x") == "DOI:10.1/x"


def test_crossref_title_as_a_string() -> None:
    item = {"DOI": "10.1/x", "title": "A Whole Title"}
    connector = CrossrefConnector(transport=_transport(_answer({"message": {"items": [item]}}), []))
    (paper,) = connector.search("x", 1)
    assert paper.title == "A Whole Title"


@pytest.mark.parametrize(
    ("header", "wait"), [("7", 7.0), ("600", 60.0), ("soon", 1.0), (None, 1.0)]
)
def test_retry_after_is_honoured_and_capped(header: str | None, wait: float) -> None:
    sleeps: list[float] = []
    seen: list[httpx2.Request] = []
    busy = httpx2.Response(429, headers={"Retry-After": header} if header else {})
    answers = [busy, httpx2.Response(200, text="ok")]
    client = base.HttpClient(
        "test", transport=_transport(lambda r: answers[len(seen) - 1], seen), sleep=sleeps.append
    )
    assert client.get("https://example.test/x").text == "ok"
    assert sleeps == [wait]  # the larger of the backoff (1 s) and Retry-After, at most 60 s
