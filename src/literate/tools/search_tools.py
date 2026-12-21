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
import logging
from collections.abc import Callable
from typing import Any, Literal

from literate.connectors.base import (
    FACTORIES,
    Connector,
    ConnectorError,
    ConnectorUnavailableError,
    check_query,
    connector_for,
)
from literate.core.models import PaperRecord, SearchRun, utcnow
from literate.core.store import RecordExistsError
from literate.core.store_api import Store
from literate.tools.registry import Tool, ToolContext, ToolError, ToolRegistry, shorten

_log = logging.getLogger(__name__)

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


MAX_ID_TRIES = 100


def run_id_for(kind: str, database: str, query: str) -> str:
    """The base run id: ``<kind>-<UTC time>-<database>-<6 hex of the query's sha256>``."""
    digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:6]
    return f"{kind}-{utcnow():%Y%m%dT%H%M%S}-{database}-{digest}"


def create_run(store: Store, run: SearchRun) -> SearchRun:
    """Write ``run`` under its id, or ``<id>-2``, ``<id>-3``… if taken; never overwrites a run.

    Raises:
        RecordExistsError: :data:`MAX_ID_TRIES` ids in a row are taken.
    """
    base = run.run_id
    for n in range(1, MAX_ID_TRIES + 1):
        candidate = run if n == 1 else run.model_copy(update={"run_id": f"{base}-{n}"})
        try:
            store.create_search_run(candidate)
        except RecordExistsError:
            continue
        return candidate
    raise RecordExistsError(f"no free search run id after {base}-{MAX_ID_TRIES}")


def run_search(
    store: Store,
    provider: ConnectorProvider,
    database: str,
    query: str,
    limit: int,
    *,
    protocol_version: int,
    by: str,
    kind: Literal["pilot", "full"] = "pilot",
    plan_version: int | None = None,
) -> tuple[SearchRun, list[PaperRecord]]:
    """Run ``query`` once against ``database`` and write it as a search run of ``kind``.

    A database that cannot run is a ``skipped`` run and a connector failure a ``failed`` one, both
    with the reason; neither raises. The connector is closed afterwards. A ``full`` run keeps the
    records it returned; a pilot keeps only their ids.

    Returns:
        The run as written and the records it returned.

    Raises:
        ValueError: an empty query or a limit outside 1..100 (nothing is written).
    """
    query = query.strip()
    check_query(query, limit)
    run = SearchRun(
        run_id=run_id_for(kind, database, query),
        database=database,
        query=query,
        protocol_version=protocol_version,
        kind=kind,
        by=by,
        plan_version=plan_version,
        limit=limit,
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
            page = connector.search_page(query, limit)
        except ConnectorError as exc:
            run = run.model_copy(update={"status": "failed", "reason": str(exc)})
        except Exception as exc:  # a connector bug still leaves a recorded run
            _log.exception("the %s search failed unexpectedly", database)
            run = run.model_copy(update={"status": "failed", "reason": _unexpected(exc)})
        else:
            records = page.records
            run = run.model_copy(
                update={
                    "hits": len(records),
                    "raw_ids": [r.id for r in records],
                    "total": page.total,
                    "records": records if kind == "full" else [],
                }
            )
        finally:
            connector.close()
    return create_run(store, run), records


def _unexpected(exc: Exception) -> str:
    return shorten(f"unexpected {type(exc).__name__}: {exc}")


def make_search_database(provider: ConnectorProvider) -> Tool:
    """The ``search_database`` tool, getting its connectors from ``provider``."""

    def search_database(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
        database = str(arguments["database"])
        try:
            run, records = run_search(
                context.store,
                provider,
                database,
                str(arguments["query"]),
                int(arguments.get("limit", PILOT_LIMIT_DEFAULT)),
                protocol_version=context.protocol_version,
                by=context.by,
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return {
            "run_id": run.run_id,
            "database": database,
            "status": run.status,
            "reason": run.reason,
            "total": run.total,
            "returned": run.hits,
            "hits": [{"id": r.id, "title": r.title, "year": r.year, "doi": r.doi} for r in records],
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
