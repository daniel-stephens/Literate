"""``search_database``: the query agent's pilot search (SPEC §3.5, §3.8 gather.search).

One call runs one query against one database through its connector and returns the database's
total hit count and the first few hits, so the agent can judge a query before a person approves it.
Every call, whatever its outcome, is written as a :class:`~literate.core.models.SearchRun` with
``kind: pilot`` in ``searches/`` (SPEC §2 rule 3): a database without its key is ``skipped`` and a
connector failure ``failed``, both with the reason, and both come back to the agent as results it
can act on rather than errors. Connectors come from a provider so tests can replay recorded answers.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from literate.connectors.base import (
    FACTORIES,
    Connector,
    ConnectorError,
    ConnectorUnavailableError,
    check_query,
    connector_for,
)
from literate.core.models import SearchRun, utcnow
from literate.tools.registry import Tool, ToolContext, ToolError, ToolRegistry

PILOT_LIMIT_DEFAULT = 10
PILOT_LIMIT_MAX = 25
"""Most hits one pilot search returns: pilots are for counts and a glance, not retrieval."""
MAX_QUERY_CHARS = 1000

ConnectorProvider = Callable[[str], Connector]
"""Builds the connector for a database name; raises ``ConnectorUnavailableError`` if it cannot."""

SEARCH_DATABASE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "database": {"type": "string", "enum": list(FACTORIES)},
        "query": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_QUERY_CHARS,
            "pattern": r"\S",
            "description": "The query in the database's own syntax.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": PILOT_LIMIT_MAX,
            "description": f"How many hits to show (default {PILOT_LIMIT_DEFAULT}).",
        },
    },
    "required": ["database", "query"],
    "additionalProperties": False,
}


def pilot_run_id(context: ToolContext, database: str, query: str) -> str:
    """A new run id: ``pilot-<UTC time>-<database>-<query hash>``, suffixed ``-2``… if taken."""
    digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:6]
    base = f"pilot-{utcnow():%Y%m%dT%H%M%S}-{database}-{digest}"
    taken = set(context.store.list_search_runs())
    run_id, n = base, 1
    while run_id in taken:
        n += 1
        run_id = f"{base}-{n}"
    return run_id


def make_search_database(provider: ConnectorProvider) -> Tool:
    """The ``search_database`` tool, getting its connectors from ``provider``."""

    def search_database(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
        database = str(arguments["database"])
        query = str(arguments["query"]).strip()
        limit = int(arguments.get("limit", PILOT_LIMIT_DEFAULT))
        try:
            check_query(query, limit)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        run = SearchRun(
            run_id=pilot_run_id(context, database, query),
            database=database,
            query=query,
            protocol_version=context.protocol_version,
            kind="pilot",
            by=context.by,
        )
        hits: list[dict[str, Any]] = []
        try:
            connector = provider(database)
        except ConnectorUnavailableError as exc:
            run = run.model_copy(update={"status": "skipped", "reason": str(exc)})
        else:
            try:
                page = connector.search_page(query, limit)
            except ConnectorError as exc:
                run = run.model_copy(update={"status": "failed", "reason": str(exc)})
            else:
                run = run.model_copy(
                    update={
                        "hits": len(page.records),
                        "raw_ids": [r.id for r in page.records],
                        "total": page.total,
                    }
                )
                hits = [
                    {"id": r.id, "title": r.title, "year": r.year, "doi": r.doi}
                    for r in page.records
                ]
            finally:
                connector.close()
        context.store.write_search_run(run)
        return {
            "run_id": run.run_id,
            "database": database,
            "status": run.status,
            "reason": run.reason,
            "total": run.total,
            "returned": run.hits,
            "hits": hits,
        }

    return Tool(
        name="search_database",
        description=(
            "Run a pilot search: one query against one database. Returns the database's total "
            "hit count and the first hits. A database that cannot run here comes back as "
            "status 'skipped' with the reason; a failed search as 'failed'. Every call is logged."
        ),
        parameters=SEARCH_DATABASE_SCHEMA,
        fn=search_database,
    )


def register_search_tools(
    registry: ToolRegistry, provider: ConnectorProvider | None = None
) -> ToolRegistry:
    """Register ``search_database`` on ``registry``; connectors from the environment by default."""
    registry.register(make_search_database(provider or (lambda name: connector_for(name))))
    return registry
