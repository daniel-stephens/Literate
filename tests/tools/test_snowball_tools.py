"""``fetch_references`` / ``fetch_citations``: lookups logged as search runs (issue H2-6a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from literate.connectors.arxiv import ArxivConnector
from literate.connectors.base import Connector, ConnectorUnavailableError
from literate.core.models import PaperRecord
from literate.core.store import ProjectStore
from literate.runtime.base import ToolCall
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext, ToolRegistry
from literate.tools.snowball_tools import (
    LOOKUP_LIMIT_MAX,
    SNOWBALL_SOURCES,
    register_snowball_tools,
)
from tests.connectors.test_citations import _openalex, _s2

SEED = PaperRecord(id="p-deep", title="Deep learning", doi="10.1038/nature14539")


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    store.write_paper(SEED)
    store.write_paper(PaperRecord(id="p-bare", title="No identifiers at all"))
    return store


class Provider:
    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []

    def __call__(self, name: str) -> Connector:
        if name == "openalex":
            return _openalex(self.requests)
        if name == "semantic_scholar":
            return _s2(self.requests)
        if name == "arxiv":
            return ArxivConnector()
        raise ConnectorUnavailableError(f"{name} is off")


def _tools(store: ProjectStore, provider: Any) -> StageTools:
    registry = register_snowball_tools(ToolRegistry(), provider)
    context = ToolContext(store=store, checkpoint="gather.snowball", protocol_version=1, by="dana")
    return StageTools(registry, context)


def _call(tools: StageTools, name: str, **arguments: Any) -> Any:
    return tools.call(ToolCall(id="c1", name=name, arguments=arguments))


def test_fetch_references_returns_and_logs_the_lookup(store: ProjectStore) -> None:
    provider = Provider()
    result = _call(
        _tools(store, provider), "fetch_references", paper_id="p-deep", database="openalex", limit=3
    )
    assert result.error is None
    out = result.output
    assert out["status"] == "ok" and out["direction"] == "references" and out["total"] == 53
    assert out["returned"] == 3 and {h["id"] for h in out["hits"]} >= {"openalex-W407547601"}
    assert provider.requests[0].url.path == "/works/doi:10.1038/nature14539"
    run = store.read_search_run(out["run_id"])
    assert run.kind == "references" and run.seed_paper == "p-deep" and run.by == "dana"
    assert run.query == "doi:10.1038/nature14539" and run.database == "openalex"
    assert [r.id for r in run.records] == run.raw_ids and len(run.records) == 3
    assert run.run_id.startswith("references-")


def test_fetch_citations_from_semantic_scholar(store: ProjectStore) -> None:
    out = _call(
        _tools(store, Provider()), "fetch_citations", paper_id="p-deep", database="semantic_scholar"
    ).output
    assert out["status"] == "ok" and out["direction"] == "citations" and out["total"] is None
    run = store.read_search_run(out["run_id"])
    assert run.kind == "citations" and run.query == "DOI:10.1038/nature14539"


def test_an_unresolvable_paper_is_a_skipped_run(store: ProjectStore) -> None:
    provider = Provider()
    out = _call(
        _tools(store, provider), "fetch_references", paper_id="p-bare", database="openalex"
    ).output
    assert out["status"] == "skipped" and out["reason"].startswith("unresolvable: p-bare")
    assert provider.requests == []
    assert store.read_search_run(out["run_id"]).status == "skipped"


def test_unknown_to_the_source_unavailable_or_broken(store: ProjectStore) -> None:
    store.write_paper(PaperRecord(id="p-missing", title="t", doi="10.1/missing"))
    tools = _tools(store, Provider())
    out = _call(tools, "fetch_citations", paper_id="p-missing", database="openalex").output
    assert out["status"] == "skipped" and "no work" in out["reason"]

    def off(name: str) -> Connector:
        raise ConnectorUnavailableError("switched off")

    out = _call(
        _tools(store, off), "fetch_citations", paper_id="p-deep", database="openalex"
    ).output
    assert out["status"] == "skipped" and out["reason"] == "switched off"

    def broken(name: str) -> Connector:
        raise RuntimeError("factory bug")

    out = _call(
        _tools(store, broken), "fetch_citations", paper_id="p-deep", database="openalex"
    ).output
    assert out["status"] == "failed" and "unexpected RuntimeError" in out["reason"]
    assert len(store.list_search_runs()) == 3  # every call left a run


def test_a_source_without_lookups_fails_cleanly(store: ProjectStore) -> None:
    from literate.tools.snowball_tools import run_citation_lookup

    run, records = run_citation_lookup(
        store, Provider(), "arxiv", "p-deep", "references", 3, protocol_version=1, by="dana"
    )
    assert run.status == "failed" and "no citation lookups" in (run.reason or "") and records == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"paper_id": "p-nope", "database": "openalex"},
        {"paper_id": "../x", "database": "openalex"},
        {"paper_id": "p-deep", "database": "arxiv"},
        {"paper_id": "p-deep", "database": "openalex", "limit": LOOKUP_LIMIT_MAX + 1},
        {"paper_id": "p-deep"},
    ],
)
def test_bad_arguments_are_tool_errors(store: ProjectStore, arguments: dict[str, Any]) -> None:
    before = store.list_search_runs()
    result = _call(_tools(store, Provider()), "fetch_references", **arguments)
    assert result.error is not None and store.list_search_runs() == before


def test_offered_at_gather_snowball_only(store: ProjectStore) -> None:
    registry = default_registry()
    for checkpoint, offered in [
        ("gather.snowball", True),
        ("gather.search", False),
        ("filter", False),
    ]:
        available = StageTools(
            registry, ToolContext(store=store, checkpoint=checkpoint)
        ).available()
        assert ("fetch_references" in available and "fetch_citations" in available) is offered
    assert SNOWBALL_SOURCES == ("openalex", "semantic_scholar")


# ---- PR #70 round 1 ------------------------------------------------------------------------------


def test_an_unknown_doi_falls_back_to_the_arxiv_id(store: ProjectStore) -> None:
    store.write_paper(
        PaperRecord(
            id="p-both", title="t", doi="10.1/missing", external_ids={"arxiv": "2406.10149v3"}
        )
    )
    provider = Provider()
    out = _call(
        _tools(store, provider), "fetch_references", paper_id="p-both", database="semantic_scholar"
    ).output
    assert out["status"] == "ok" and out["returned"] == 3
    paths = [r.url.path for r in provider.requests]
    assert paths == [
        "/graph/v1/paper/DOI:10.1/missing/references",
        "/graph/v1/paper/ARXIV:2406.10149/references",
    ]
    assert store.read_search_run(out["run_id"]).query == "ARXIV:2406.10149"


def test_every_id_unknown_is_skipped_with_the_last_one_tried(store: ProjectStore) -> None:
    store.write_paper(PaperRecord(id="p-gone", title="t", doi="10.1/missing"))
    out = _call(
        _tools(store, Provider()), "fetch_citations", paper_id="p-gone", database="openalex"
    ).output
    run = store.read_search_run(out["run_id"])
    assert (
        run.status == "skipped"
        and run.query == "doi:10.1/missing"
        and "no work" in (run.reason or "")
    )


def test_lookups_are_capped_at_fifty(store: ProjectStore) -> None:
    from literate.tools.snowball_tools import run_citation_lookup

    with pytest.raises(ValueError, match="between 1 and 50"):
        run_citation_lookup(
            store, Provider(), "openalex", "p-deep", "references", 51, protocol_version=1, by="dana"
        )
    assert store.list_search_runs() == []
