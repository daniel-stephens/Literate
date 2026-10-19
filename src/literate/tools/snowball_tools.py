"""``fetch_references`` and ``fetch_citations``: snowballing lookups (SPEC §3.5, §3.8).

One call looks up what a library paper cites (backward) or what cites it (forward) in one citation
source (OpenAlex or Semantic Scholar) and returns the total and the first hits. Every call, whatever
its outcome, is written as a :class:`~literate.core.models.SearchRun` of kind ``references`` or
``citations`` with the seed paper and the records it returned (SPEC §2 rule 3). A source that cannot
run, a paper it cannot resolve (no id, DOI or arXiv id it can use) or does not know is ``skipped``,
a failed lookup ``failed``, both with the reason and neither raised.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from literate.connectors.base import (
    MAX_LIMIT,
    CitationSource,
    ConnectorError,
    ConnectorUnavailableError,
    PaperNotFoundError,
)
from literate.core.models import PaperRecord, SearchRun
from literate.core.paths import validate_id
from literate.core.store import ProjectStore, UnknownRecordError
from literate.tools.registry import Tool, ToolContext, ToolError, ToolRegistry, shorten
from literate.tools.search_tools import ConnectorProvider, create_run, run_id_for

_log = logging.getLogger(__name__)

SNOWBALL_SOURCES = ("openalex", "semantic_scholar")
"""The databases with citation lookups."""
Direction = Literal["references", "citations"]
LOOKUP_LIMIT_DEFAULT = 20
LOOKUP_LIMIT_MAX = 50


def run_citation_lookup(
    store: ProjectStore,
    provider: ConnectorProvider,
    database: str,
    paper_id: str,
    direction: Direction,
    limit: int,
    *,
    protocol_version: int,
    by: str,
) -> tuple[SearchRun, list[PaperRecord]]:
    """Look up ``paper_id``'s references or citations in ``database`` and log it as a search run.

    Returns:
        The run as written and the records it returned.

    Raises:
        UnknownRecordError: no such paper in the library (nothing is written).
        ValueError: ``limit`` outside 1..100.
    """
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}, got {limit}")
    paper = store.read_paper(paper_id)
    run = SearchRun(
        run_id=run_id_for(direction, database, paper_id),
        database=database,
        query="",
        protocol_version=protocol_version,
        kind=direction,
        by=by,
        seed_paper=paper_id,
    )
    records: list[PaperRecord] = []
    try:
        connector = provider(database)
    except ConnectorUnavailableError as exc:
        run = run.model_copy(update={"status": "skipped", "reason": str(exc)})
    except Exception as exc:  # a broken provider still leaves a recorded run
        _log.exception("building the %s connector failed", database)
        run = run.model_copy(update={"status": "failed", "reason": _unexpected(exc)})
    else:
        try:
            if not isinstance(connector, CitationSource):
                raise ConnectorError(f"{database}: has no citation lookups")
            key = connector.resolve(paper)
            if key is None:
                run = run.model_copy(
                    update={
                        "status": "skipped",
                        "reason": f"unresolvable: {paper_id} has no id, DOI or arXiv id "
                        f"{database} can look up",
                    }
                )
            else:
                run = run.model_copy(update={"query": key})
                lookup = connector.references if direction == "references" else connector.citations
                page = lookup(key, limit)
                records = page.records
                run = run.model_copy(
                    update={
                        "hits": len(records),
                        "raw_ids": [r.id for r in records],
                        "total": page.total,
                        "records": records,
                    }
                )
        except PaperNotFoundError as exc:
            run = run.model_copy(update={"status": "skipped", "reason": str(exc)})
        except ConnectorError as exc:
            run = run.model_copy(update={"status": "failed", "reason": str(exc)})
        except Exception as exc:  # a connector bug still leaves a recorded run
            _log.exception("the %s %s lookup failed unexpectedly", database, direction)
            run = run.model_copy(update={"status": "failed", "reason": _unexpected(exc)})
        finally:
            connector.close()
    return create_run(store, run), records


def _unexpected(exc: Exception) -> str:
    return shorten(f"unexpected {type(exc).__name__}: {exc}")


def _schema(direction: Direction) -> dict[str, Any]:
    what = "cites" if direction == "references" else "is cited by"
    return {
        "type": "object",
        "properties": {
            "paper_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
                "description": f"The library paper whose {direction} to fetch (what it {what}).",
            },
            "database": {"type": "string", "enum": list(SNOWBALL_SOURCES)},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": LOOKUP_LIMIT_MAX,
                "description": f"How many to return (default {LOOKUP_LIMIT_DEFAULT}).",
            },
        },
        "required": ["paper_id", "database"],
        "additionalProperties": False,
    }


def make_lookup_tool(direction: Direction, provider: ConnectorProvider) -> Tool:
    """``fetch_references`` or ``fetch_citations``, getting connectors from ``provider``."""

    def lookup(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
        paper_id = str(arguments["paper_id"])
        database = str(arguments["database"])
        try:
            validate_id(paper_id)
            run, records = run_citation_lookup(
                context.store,
                provider,
                database,
                paper_id,
                direction,
                int(arguments.get("limit", LOOKUP_LIMIT_DEFAULT)),
                protocol_version=context.protocol_version,
                by=context.by,
            )
        except (UnknownRecordError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {
            "run_id": run.run_id,
            "paper_id": paper_id,
            "database": database,
            "direction": direction,
            "status": run.status,
            "reason": run.reason,
            "total": run.total,
            "returned": run.hits,
            "hits": [{"id": r.id, "title": r.title, "year": r.year, "doi": r.doi} for r in records],
        }

    backward = direction == "references"
    return Tool(
        name=f"fetch_{direction}",
        description=(
            ("The papers a library paper cites (backward snowballing). " if backward else "")
            + ("The papers citing a library paper (forward snowballing). " if not backward else "")
            + "Returns the total and the first hits; a paper the source cannot resolve comes back "
            "as status 'skipped' with the reason. Every call is logged."
        ),
        parameters=_schema(direction),
        fn=lookup,
    )


def register_snowball_tools(
    registry: ToolRegistry, provider: ConnectorProvider | None = None
) -> ToolRegistry:
    """Register both lookups on ``registry``; connectors from the environment by default."""
    from literate.connectors.base import connector_for

    source = provider or (lambda name: connector_for(name))
    registry.register(make_lookup_tool("references", source))
    registry.register(make_lookup_tool("citations", source))
    return registry
