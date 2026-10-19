"""``search_database``: pilot searches logged as search runs (issue H2-4a); no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from literate.connectors.base import (
    FACTORIES,
    Connector,
    ConnectorUnavailableError,
    connector_for,
)
from literate.connectors.openalex import OpenAlexConnector
from literate.core.store import ProjectStore
from literate.runtime.base import ToolCall
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext, ToolError, ToolRegistry
from literate.tools.search_tools import (
    PILOT_LIMIT_MAX,
    SEARCH_DATABASE_SCHEMA,
    make_search_database,
    register_search_tools,
)

FIXTURES = Path(__file__).parents[1] / "connectors" / "fixtures"
OPENALEX = (FIXTURES / "openalex_search.json").read_text(encoding="utf-8")


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


class Provider:
    """Connectors replaying fixed answers; records what was asked and what was closed."""

    def __init__(self, answer: httpx2.Response | None = None) -> None:
        self.answer = answer or httpx2.Response(200, text=OPENALEX)
        self.requests: list[httpx2.Request] = []
        self.closed = 0

    def __call__(self, name: str) -> Connector:
        if name == "scopus":
            raise ConnectorUnavailableError("SCOPUS_API_KEY is not set")

        def handler(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            return self.answer

        connector = OpenAlexConnector(transport=httpx2.MockTransport(handler))
        original = connector.close

        def close() -> None:
            self.closed += 1
            original()

        connector.close = close  # type: ignore[method-assign]
        return connector


def _tools(store: ProjectStore, provider: Provider) -> StageTools:
    registry = register_search_tools(ToolRegistry(), provider)
    context = ToolContext(
        store=store, checkpoint="gather.search", protocol_version=2, by="query-agent"
    )
    return StageTools(registry, context)


def _call(tools: StageTools, **arguments: Any) -> Any:
    return tools.call(ToolCall(id="c1", name="search_database", arguments=arguments))


def test_a_pilot_search_returns_the_total_and_first_hits(store: ProjectStore) -> None:
    provider = Provider()
    result = _call(_tools(store, provider), database="openalex", query=" long context ", limit=3)
    assert result.error is None
    out = result.output
    assert out["status"] == "ok" and out["database"] == "openalex" and out["reason"] is None
    assert out["total"] == 287135 and out["returned"] == 3
    assert out["hits"][0] == {
        "id": "openalex-W4406880071",
        "title": "LongReason: A Synthetic Long-Context Reasoning Benchmark via Context Expansion",
        "year": 2025,
        "doi": "10.48550/arxiv.2501.15089",
    }
    (request,) = provider.requests
    assert request.url.params["search"] == "long context"  # stripped
    assert request.url.params["per-page"] == "3"
    assert provider.closed == 1


def test_every_pilot_is_written_as_a_search_run(store: ProjectStore) -> None:
    out = _call(_tools(store, Provider()), database="openalex", query="long context").output
    (run_id,) = store.list_search_runs()
    assert out["run_id"] == run_id and run_id.startswith("pilot-") and "-openalex-" in run_id
    run = store.read_search_run(run_id)
    assert run.kind == "pilot" and run.database == "openalex" and run.query == "long context"
    assert run.status == "ok" and run.total == 287135 and run.hits == 3
    assert run.raw_ids == [h["id"] for h in out["hits"]]
    assert run.protocol_version == 2 and run.by == "query-agent"


def test_the_same_query_twice_gets_two_runs(store: ProjectStore) -> None:
    tools = _tools(store, Provider())
    first = _call(tools, database="openalex", query="x").output["run_id"]
    second = _call(tools, database="openalex", query="x").output["run_id"]
    assert first != second and len(store.list_search_runs()) == 2


def test_a_database_without_its_key_is_skipped_and_logged(store: ProjectStore) -> None:
    provider = Provider()
    result = _call(_tools(store, provider), database="scopus", query="x")
    assert result.error is None  # a result the agent can act on, not an error
    out = result.output
    assert out["status"] == "skipped" and out["reason"] == "SCOPUS_API_KEY is not set"
    assert out["total"] is None and out["hits"] == []
    run = store.read_search_run(out["run_id"])
    assert run.status == "skipped" and run.reason == "SCOPUS_API_KEY is not set"
    assert provider.requests == []


def test_a_failed_search_is_logged_with_the_reason(store: ProjectStore) -> None:
    provider = Provider(httpx2.Response(404, text="gone"))
    out = _call(_tools(store, provider), database="openalex", query="x").output
    assert out["status"] == "failed" and "openalex: HTTP 404" in out["reason"]
    run = store.read_search_run(out["run_id"])
    assert run.status == "failed" and run.reason == out["reason"] and run.hits == 0
    assert provider.closed == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"database": "openalex", "query": ""},
        {"database": "openalex", "query": "   "},
        {"database": "openalex", "query": "x" * 1001},
        {"database": "openalex", "query": "x", "limit": 0},
        {"database": "openalex", "query": "x", "limit": PILOT_LIMIT_MAX + 1},
        {"database": "google", "query": "x"},
        {"query": "x"},
        {"database": "openalex", "query": "x", "extra": 1},
    ],
)
def test_bad_arguments_are_tool_errors_and_write_nothing(
    store: ProjectStore, arguments: dict[str, Any]
) -> None:
    provider = Provider()
    result = _call(_tools(store, provider), **arguments)
    assert result.error is not None
    assert store.list_search_runs() == [] and provider.requests == []


def test_a_blank_query_past_the_schema_is_still_refused(store: ProjectStore) -> None:
    tool = make_search_database(Provider())
    context = ToolContext(store=store, checkpoint="gather.search")
    with pytest.raises(ToolError, match="must not be empty"):  # a direct call skips the schema
        tool.fn(context, {"database": "openalex", "query": " \t"})
    assert store.list_search_runs() == []


def test_schema_lists_every_database() -> None:
    assert SEARCH_DATABASE_SCHEMA["properties"]["database"]["enum"] == list(FACTORIES)
    assert SEARCH_DATABASE_SCHEMA["properties"]["limit"]["maximum"] == PILOT_LIMIT_MAX


def test_offered_at_gather_search_only(store: ProjectStore) -> None:
    registry = default_registry()
    assert "search_database" in registry
    for checkpoint, offered in [("gather.search", True), ("scoping", False), ("filter", False)]:
        tools = StageTools(registry, ToolContext(store=store, checkpoint=checkpoint))
        assert ("search_database" in tools.available()) is offered, checkpoint


def test_connector_for_builds_one_connector() -> None:
    connector = connector_for("arxiv", env={})
    try:
        assert connector.name == "arxiv"
    finally:
        connector.close()
    with pytest.raises(ConnectorUnavailableError, match="IEEE_API_KEY"):
        connector_for("ieee", env={})
    with pytest.raises(KeyError, match="no connector"):
        connector_for("google", env={})


# ---- PR #59 round 1 ------------------------------------------------------------------------------


def test_an_unexpected_connector_error_is_still_a_recorded_run(store: ProjectStore) -> None:
    def broken(name: str) -> Connector:
        raise RuntimeError("provider bug")

    out = _call(_tools(store, broken), database="openalex", query="x").output  # type: ignore[arg-type]
    assert out["status"] == "failed" and out["reason"] == "unexpected RuntimeError: provider bug"
    assert store.read_search_run(out["run_id"]).status == "failed"


def test_a_search_that_raises_unexpectedly_is_recorded_and_closed(store: ProjectStore) -> None:
    provider = Provider(httpx2.Response(200, json={"results": [], "meta": ["not", "a", "dict"]}))
    out = _call(_tools(store, provider), database="openalex", query="x").output
    assert out["status"] == "ok" and out["total"] is None  # a malformed meta is no total

    class Exploding(Provider):
        def __call__(self, name: str) -> Connector:
            connector = super().__call__(name)

            def boom(query: str, limit: int = 10) -> Any:
                raise KeyError("parser bug")

            connector.search_page = boom  # type: ignore[method-assign]
            return connector

    exploding = Exploding()
    out = _call(_tools(store, exploding), database="openalex", query="y").output
    assert out["status"] == "failed" and "unexpected KeyError" in out["reason"]
    assert exploding.closed == 1


def test_run_ids_never_overwrite(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from literate.tools import search_tools

    monkeypatch.setattr(search_tools, "run_id_for", lambda kind, database, query: "pilot-fixed")
    tools = _tools(store, Provider())
    ids = [_call(tools, database="openalex", query="x").output["run_id"] for _ in range(3)]
    assert ids == ["pilot-fixed", "pilot-fixed-2", "pilot-fixed-3"]
    assert store.list_search_runs() == sorted(ids)
