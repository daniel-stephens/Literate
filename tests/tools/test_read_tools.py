"""The read tools: brief, protocol, paper list, page text, text search (issue H0-6b)."""

import json
from pathlib import Path
from typing import Any

import pytest

from literate.core.models import PageText, PaperRecord
from literate.core.store import ProjectStore
from literate.runtime.base import ToolCall
from literate.tools import default_registry
from literate.tools.read_tools import (
    LIST_LIMIT_DEFAULT,
    LIST_LIMIT_MAX,
    PAGES_MAX_CHARS_DEFAULT,
    PAGES_MAX_CHARS_MAX,
    READ_TOOLS,
    SEARCH_LIMIT_MAX,
    list_papers,
    read_brief,
    read_paper_pages,
    read_protocol,
    register_read_tools,
    search_paper_text,
)
from literate.tools.registry import (
    TOOL_CALL_EVENT,
    StageTools,
    ToolContext,
    ToolError,
    ToolRegistry,
)

PAGES = {
    "p-alpha": [
        "Large language models are evaluated on long documents with multi-step questions.",
        "Our benchmark measures reasoning over narratives; agreement with humans is reported.",
        "Appendix: prompts and hyper-parameters.",
    ],
    "p-beta": [
        "Reasoning, reasoning and more reasoning: a survey of evaluation methods for reasoning.",
        "Citation formats and references.",
    ],
    "p-gamma": None,  # in the library, not ingested
}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    for paper_id, pages in PAGES.items():
        record = PaperRecord(
            id=paper_id,
            title=f"Title of {paper_id}",
            authors=["A. Author"],
            year=2024,
            doi=f"10.1/{paper_id}",
            abstract="should not be listed",
        )
        if pages is not None:
            text_path = store.write_pages(
                paper_id, [PageText(page=i + 1, text=t) for i, t in enumerate(pages)]
            )
            record = record.model_copy(update={"text_path": text_path, "page_count": len(pages)})
        store.write_paper(record)
    return store


def ctx(store: ProjectStore, checkpoint: str = "scoping") -> ToolContext:
    return ToolContext(store=store, checkpoint=checkpoint, protocol_version=1)


# ---- brief and protocol -------------------------------------------------------------------------


def test_read_brief(store: ProjectStore) -> None:
    store.write_version("brief", "v1 text")
    store.write_version("brief", "v2 text")
    assert read_brief(ctx(store), {}) == {"version": 2, "text": "v2 text"}


def test_read_brief_without_brief(store: ProjectStore) -> None:
    with pytest.raises(ToolError, match="no brief yet"):
        read_brief(ctx(store), {})


def test_read_protocol(store: ProjectStore) -> None:
    store.write_version("protocol", "questions: v1")
    store.write_version("protocol", "questions: v2")
    assert read_protocol(ctx(store), {}) == {"version": 2, "text": "questions: v2"}
    assert read_protocol(ctx(store), {"version": 1}) == {"version": 1, "text": "questions: v1"}


def test_read_protocol_errors(store: ProjectStore) -> None:
    with pytest.raises(ToolError, match="no protocol yet"):
        read_protocol(ctx(store), {})
    store.write_version("protocol", "questions: v1")
    with pytest.raises(ToolError, match="no protocol version 3"):
        read_protocol(ctx(store), {"version": 3})


# ---- papers -------------------------------------------------------------------------------------


def test_list_papers(store: ProjectStore) -> None:
    out = list_papers(ctx(store), {})
    assert out["count"] == 3 and out["offset"] == 0
    assert [p["id"] for p in out["papers"]] == ["p-alpha", "p-beta", "p-gamma"]
    alpha = out["papers"][0]
    assert alpha == {
        "id": "p-alpha",
        "title": "Title of p-alpha",
        "authors": ["A. Author"],
        "year": 2024,
        "doi": "10.1/p-alpha",
        "found_via": "upload",
        "page_count": 3,
        "has_text": True,
    }
    assert out["papers"][2]["has_text"] is False and out["papers"][2]["page_count"] is None
    assert "abstract" not in json.dumps(out) and "should not be listed" not in json.dumps(out)


def test_list_papers_pagination(store: ProjectStore) -> None:
    first = list_papers(ctx(store), {"limit": 2})
    assert [p["id"] for p in first["papers"]] == ["p-alpha", "p-beta"] and first["count"] == 3
    rest = list_papers(ctx(store), {"limit": 2, "offset": 2})
    assert [p["id"] for p in rest["papers"]] == ["p-gamma"] and rest["offset"] == 2
    assert list_papers(ctx(store), {"offset": 10})["papers"] == []
    # the schema bounds the page size
    tool = next(t for t in READ_TOOLS if t.name == "list_papers")
    assert tool.validate_arguments({"limit": LIST_LIMIT_MAX}) is None
    assert tool.validate_arguments({"limit": LIST_LIMIT_MAX + 1}) is not None
    assert tool.validate_arguments({"limit": 0}) is not None
    assert tool.validate_arguments({"offset": -1}) is not None
    assert tool.validate_arguments({"unknown": 1}) is not None
    assert 1 <= LIST_LIMIT_DEFAULT <= LIST_LIMIT_MAX


def test_read_paper_pages(store: ProjectStore) -> None:
    out = read_paper_pages(ctx(store), {"paper_id": "p-alpha"})
    assert out["paper_id"] == "p-alpha" and out["page_count"] == 3 and out["truncated"] is False
    assert [p["page"] for p in out["pages"]] == [1, 2, 3]
    assert out["pages"][1]["text"].startswith("Our benchmark")
    some = read_paper_pages(ctx(store), {"paper_id": "p-alpha", "pages": [3, 1, 1]})
    assert [p["page"] for p in some["pages"]] == [1, 3]  # sorted, de-duplicated


def test_read_paper_pages_errors(store: ProjectStore) -> None:
    with pytest.raises(ToolError, match="no paper 'nope'"):
        read_paper_pages(ctx(store), {"paper_id": "nope"})
    with pytest.raises(ToolError, match="no page text for paper 'p-gamma'"):
        read_paper_pages(ctx(store), {"paper_id": "p-gamma"})
    with pytest.raises(ToolError, match="has no page 4, 9 \\(it has 3 pages\\)"):
        read_paper_pages(ctx(store), {"paper_id": "p-alpha", "pages": [4, 9, 1]})
    tool = next(t for t in READ_TOOLS if t.name == "read_paper_pages")
    assert tool.validate_arguments({}) is not None  # paper_id is required
    assert tool.validate_arguments({"paper_id": "p", "pages": []}) is not None
    assert tool.validate_arguments({"paper_id": "p", "pages": [0]}) is not None
    assert tool.validate_arguments({"paper_id": "p", "max_chars": 10}) is not None
    assert tool.validate_arguments({"paper_id": "p", "max_chars": PAGES_MAX_CHARS_MAX}) is None
    assert (
        tool.validate_arguments({"paper_id": "p", "max_chars": PAGES_MAX_CHARS_MAX + 1}) is not None
    )
    assert PAGES_MAX_CHARS_DEFAULT <= PAGES_MAX_CHARS_MAX


def test_read_paper_pages_truncation(store: ProjectStore) -> None:
    long_pages = [PageText(page=1, text="a" * 300), PageText(page=2, text="b" * 300)]
    store.write_pages("p-beta", long_pages)
    out = read_paper_pages(ctx(store), {"paper_id": "p-beta", "max_chars": 400})
    assert out["truncated"] is True
    assert [len(p["text"]) for p in out["pages"]] == [300, 100]
    assert out["pages"][1]["text"] == "b" * 100
    # an exact fit is not truncated; a cap that stops before a requested page is
    assert (
        read_paper_pages(ctx(store), {"paper_id": "p-beta", "max_chars": 600})["truncated"] is False
    )
    cut = read_paper_pages(ctx(store), {"paper_id": "p-beta", "max_chars": 300})
    assert cut["truncated"] is True and [p["page"] for p in cut["pages"]] == [1]
    assert PAGES_MAX_CHARS_DEFAULT >= 10_000


# ---- search -------------------------------------------------------------------------------------


def test_search_paper_text_ranks_relevant_pages(store: ProjectStore) -> None:
    out = search_paper_text(ctx(store), {"query": "reasoning"})
    assert out["query"] == "reasoning" and out["papers_searched"] == 2  # p-gamma has no text
    assert [(h["paper_id"], h["page"]) for h in out["hits"]] == [("p-beta", 1), ("p-alpha", 2)]
    assert out["hits"][0]["score"] > out["hits"][1]["score"] > 0
    assert "reasoning" in out["hits"][0]["snippet"].lower()
    assert "note" not in out
    # restricted to given papers
    only = search_paper_text(ctx(store), {"query": "reasoning", "paper_ids": ["p-alpha"]})
    assert [h["paper_id"] for h in only["hits"]] == ["p-alpha"] and only["papers_searched"] == 1
    # limit
    assert len(search_paper_text(ctx(store), {"query": "reasoning", "limit": 1})["hits"]) == 1


def test_search_paper_text_is_deterministic(store: ProjectStore) -> None:
    first = search_paper_text(ctx(store), {"query": "evaluation reasoning narratives"})
    second = search_paper_text(ctx(store), {"query": "evaluation reasoning narratives"})
    assert first == second
    # equal scores break ties by paper id then page
    store.write_pages(
        "p-alpha", [PageText(page=1, text="same words"), PageText(page=2, text="same words")]
    )
    store.write_pages("p-beta", [PageText(page=1, text="same words")])
    out = search_paper_text(ctx(store), {"query": "same"})
    assert [(h["paper_id"], h["page"]) for h in out["hits"]] == [
        ("p-alpha", 1),
        ("p-alpha", 2),
        ("p-beta", 1),
    ]


def test_search_paper_text_edge_cases(store: ProjectStore) -> None:
    empty = search_paper_text(ctx(store), {"query": ""})
    assert empty["hits"] == [] and empty["note"] == "no searchable terms in the query"
    stop = search_paper_text(ctx(store), {"query": "the and of"})
    assert stop["hits"] == [] and stop["note"] == "no searchable terms in the query"
    none = search_paper_text(ctx(store), {"query": "quantum chromodynamics"})
    assert none["hits"] == [] and none["note"] == "no page matches the query"
    with pytest.raises(ToolError, match="no paper 'nope', 'zip' in the library"):
        search_paper_text(ctx(store), {"query": "x", "paper_ids": ["nope", "p-alpha", "zip"]})
    # a paper without text is searched as nothing, not an error
    gamma = search_paper_text(ctx(store), {"query": "reasoning", "paper_ids": ["p-gamma"]})
    assert gamma["hits"] == [] and gamma["papers_searched"] == 0
    assert gamma["note"] == "none of the given papers has extracted text yet"
    # a library with no text at all
    bare = ProjectStore.create(store.path.parent, "bare", "Bare", "scoping")
    assert search_paper_text(ctx(bare), {"query": "reasoning"})["note"] == (
        "no paper has extracted text yet"
    )
    assert (
        search_paper_text(ctx(bare), {"query": "the"})["note"] == "no searchable terms in the query"
    )
    tool = next(t for t in READ_TOOLS if t.name == "search_paper_text")
    assert tool.validate_arguments({}) is not None  # query is required
    assert tool.validate_arguments({"query": "x", "limit": SEARCH_LIMIT_MAX + 1}) is not None
    assert tool.validate_arguments({"query": "x", "paper_ids": [""]}) is not None
    assert tool.validate_arguments({"query": "x", "paper_ids": []}) is not None  # empty list: no


# ---- registration -------------------------------------------------------------------------------


def test_registered_and_offered(store: ProjectStore) -> None:
    names = ["list_papers", "read_brief", "read_paper_pages", "read_protocol", "search_paper_text"]
    registry = register_read_tools(ToolRegistry())
    assert registry.names() == names
    assert default_registry().names() == sorted(
        [*names, "fetch_citations", "fetch_references", "search_database"]
    )
    for tool in READ_TOOLS:
        assert tool.parameters.get("additionalProperties") is False, tool.name
        assert tool.validate_arguments({"unexpected": 1}) is not None, tool.name
    for checkpoint in ("scoping", "filter", "review", "synthesis"):
        assert StageTools(registry, ctx(store, checkpoint)).available() == names, checkpoint
    assert StageTools(registry, ctx(store, "gather.search")).available() == [
        "read_brief",
        "read_protocol",
    ]
    assert StageTools(registry, ctx(store, "project")).available() == []


def _snapshot(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def test_read_tools_do_not_write(store: ProjectStore) -> None:
    store.write_version("brief", "brief")
    store.write_version("protocol", "protocol")
    before = _snapshot(store.path)
    tools = StageTools(default_registry(), ctx(store, "review"))
    calls: list[tuple[str, dict[str, Any]]] = [
        ("read_brief", {}),
        ("read_protocol", {}),
        ("list_papers", {}),
        ("read_paper_pages", {"paper_id": "p-alpha", "pages": [1]}),
        ("search_paper_text", {"query": "reasoning"}),
        ("read_paper_pages", {"paper_id": "p-gamma"}),  # an error path, too
    ]
    results = [
        tools.call(ToolCall(id=str(i), name=n, arguments=a)) for i, (n, a) in enumerate(calls)
    ]
    assert [r.error is None for r in results] == [True] * 5 + [False]
    after = _snapshot(store.path)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed == {"events.jsonl"}  # only the tool.call audit trail
    events = [e for e in store.read("events") if e.kind == TOOL_CALL_EVENT]
    assert len(events) == 6 and events[-1].data["ok"] is False
