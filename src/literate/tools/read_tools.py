"""The read-only stage tools (SPEC §3.5): brief, protocol, paper list, page text and text search.

Each tool is a plain function ``fn(context, arguments) -> dict`` that reaches the project only
through ``context.store``. Store errors become :class:`ToolError` so the agent gets a reason and
the stage keeps running. Outputs are capped (``limit``, ``max_chars``) so one tool result cannot
blow the prompt or the budget. :func:`register_read_tools` puts all five on a registry.
"""

from __future__ import annotations

from typing import Any

from literate.core.models import PaperRecord
from literate.core.store import UnknownRecordError
from literate.tools.registry import NO_ARGUMENTS, Tool, ToolContext, ToolError, ToolRegistry
from literate.tools.textsearch import Document, rank, tokenize

LIST_LIMIT_DEFAULT = 100
LIST_LIMIT_MAX = 500
PAGES_MAX_CHARS_DEFAULT = 40_000
PAGES_MAX_CHARS_MAX = 200_000
SEARCH_LIMIT_DEFAULT = 10
SEARCH_LIMIT_MAX = 50
WITHHELD = (
    "a calibration paper no person has answered yet, so its text is not available here; say that "
    "you can talk about it once it has been answered, and do not say what it reports"
)
"""Why the text of a paper in ``ToolContext.withheld`` is not given."""


def read_brief(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """The latest version of the project brief."""
    latest = context.store.read_latest("brief")
    if latest is None:
        raise ToolError("the project has no brief yet")
    version, text = latest
    return {"version": version, "text": text}


READ_PROTOCOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "version": {
            "type": "integer",
            "minimum": 1,
            "description": "A specific protocol version; the latest when omitted.",
        }
    },
    "additionalProperties": False,
}


def read_protocol(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """The latest protocol (question set and criteria), or one version of it."""
    store = context.store
    if "version" in arguments:
        number = int(arguments["version"])
        try:
            return {"version": number, "text": store.read_version("protocol", number)}
        except UnknownRecordError as exc:
            raise ToolError(str(exc)) from exc
    latest = store.read_latest("protocol")
    if latest is None:
        raise ToolError("the project has no protocol yet")
    version, text = latest
    return {"version": version, "text": text}


LIST_PAPERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "limit": {"type": "integer", "minimum": 1, "maximum": LIST_LIMIT_MAX},
        "offset": {"type": "integer", "minimum": 0},
    },
    "additionalProperties": False,
}


def _paper_summary(record: PaperRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "title": record.title,
        "authors": record.authors,
        "year": record.year,
        "doi": record.doi,
        "found_via": record.found_via,
        "page_count": record.page_count,
        "has_text": record.text_path is not None,
    }


def list_papers(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """The papers in the library (metadata only, no abstracts), sorted by id, paginated."""
    store = context.store
    limit = int(arguments.get("limit", LIST_LIMIT_DEFAULT))
    offset = int(arguments.get("offset", 0))
    ids = store.list_papers()
    page = ids[offset : offset + limit]
    return {
        "count": len(ids),
        "offset": offset,
        "papers": [_paper_summary(store.read_paper(paper_id)) for paper_id in page],
    }


READ_PAPER_PAGES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "paper_id": {"type": "string", "minLength": 1},
        "pages": {
            "type": "array",
            "items": {"type": "integer", "minimum": 1},
            "minItems": 1,
            "description": "Page numbers to read; every page when omitted.",
        },
        "max_chars": {"type": "integer", "minimum": 100, "maximum": PAGES_MAX_CHARS_MAX},
    },
    "required": ["paper_id"],
    "additionalProperties": False,
}


def read_paper_pages(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Page-numbered text of one paper, capped at ``max_chars`` (the last page is truncated)."""
    store = context.store
    paper_id = arguments["paper_id"]
    if not store.has_paper(paper_id):
        raise ToolError(f"no paper {paper_id!r} in the library")
    if paper_id in context.withheld:
        raise ToolError(f"paper {paper_id!r}: {WITHHELD}")
    try:
        pages = store.read_pages(paper_id)
    except UnknownRecordError as exc:
        raise ToolError(str(exc)) from exc
    by_number = {p.page: p.text for p in pages}
    wanted = sorted(set(arguments.get("pages", list(by_number))))
    missing = [n for n in wanted if n not in by_number]
    if missing:
        raise ToolError(
            f"paper {paper_id!r} has no page {', '.join(map(str, missing))} "
            f"(it has {len(pages)} pages)"
        )
    budget = int(arguments.get("max_chars", PAGES_MAX_CHARS_DEFAULT))
    out: list[dict[str, Any]] = []
    truncated = False
    for number in wanted:
        text = by_number[number]
        if len(text) > budget:
            text = text[:budget]
            truncated = True
        out.append({"page": number, "text": text})
        budget -= len(text)
        if budget <= 0:
            truncated = truncated or number != wanted[-1]
            break
    return {"paper_id": paper_id, "page_count": len(pages), "pages": out, "truncated": truncated}


SEARCH_PAPER_TEXT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "paper_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "description": "Restrict the search to these papers; every paper when omitted.",
        },
        "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_LIMIT_MAX},
    },
    "required": ["query"],
    "additionalProperties": False,
}


def search_paper_text(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """BM25 search over pages; each hit is a paper, a page, a score and a snippet."""
    store = context.store
    limit = int(arguments.get("limit", SEARCH_LIMIT_DEFAULT))
    ids = arguments.get("paper_ids")
    if ids is not None:
        unknown = [i for i in ids if not store.has_paper(i)]
        if unknown:
            raise ToolError(f"no paper {', '.join(repr(i) for i in unknown)} in the library")
        ids = sorted(set(ids))
    else:
        ids = store.list_papers()
    withheld = [i for i in ids if i in context.withheld]
    ids = [i for i in ids if i not in context.withheld]
    documents: list[Document] = []
    searched: list[str] = []
    for paper_id in ids:
        try:
            pages = store.read_pages(paper_id)
        except UnknownRecordError:
            continue  # not ingested yet: nothing to search
        searched.append(paper_id)
        documents.extend(Document(paper_id, p.page, p.text) for p in pages)
    hits = rank(arguments["query"], documents, limit)
    result: dict[str, Any] = {
        "query": arguments["query"],
        "papers_searched": len(searched),
        "hits": [
            {
                "paper_id": h.paper_id,
                "page": h.page,
                "score": round(h.score, 4),
                "snippet": h.snippet,
            }
            for h in hits
        ],
    }
    if withheld:  # said, so an answer does not pass over them in silence
        result["not_searched"] = {"paper_ids": withheld, "reason": WITHHELD}
    if not hits:
        if not _has_terms(arguments["query"]):
            result["note"] = "no searchable terms in the query"
        elif not documents and not withheld:
            result["note"] = (
                "none of the given papers has extracted text yet"
                if arguments.get("paper_ids") is not None
                else "no paper has extracted text yet"
            )
        elif documents:
            result["note"] = "no page matches the query"
    return result


def _has_terms(query: str) -> bool:
    return bool(tokenize(query))


READ_TOOLS: tuple[Tool, ...] = (
    Tool(
        name="read_brief",
        description="Read the latest version of the project brief, the review's shared memory.",
        parameters=NO_ARGUMENTS,
        fn=read_brief,
    ),
    Tool(
        name="read_protocol",
        description=(
            "Read the protocol (question set and inclusion/exclusion criteria), latest or by "
            "version."
        ),
        parameters=READ_PROTOCOL_SCHEMA,
        fn=read_protocol,
    ),
    Tool(
        name="list_papers",
        description="List the papers in the library with their metadata, sorted by id, paginated.",
        parameters=LIST_PAPERS_SCHEMA,
        fn=list_papers,
    ),
    Tool(
        name="read_paper_pages",
        description="Read the page-numbered text of one paper: all pages or the given numbers.",
        parameters=READ_PAPER_PAGES_SCHEMA,
        fn=read_paper_pages,
    ),
    Tool(
        name="search_paper_text",
        description=(
            "Search the page text of the library (or of the given papers) and get the "
            "best-matching pages with snippets."
        ),
        parameters=SEARCH_PAPER_TEXT_SCHEMA,
        fn=search_paper_text,
    ),
)


def register_read_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register the five read tools on ``registry`` and return it."""
    for tool in READ_TOOLS:
        registry.register(tool)
    return registry
