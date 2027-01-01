"""Searches the person ran on each database's own site, with what they recorded (#1047).

Query help drafts each database's query; the person runs it on the database's site and records
how many records it returned and when (``PlannedQuery.retrieved`` and ``searched_on``). The
exports read them here, from the latest query-help plan, so the appendix, the methods section and
the checklists agree.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict

from literate.core.databases import DATABASES
from literate.core.queryplan import QUERY_HELP_KIND, QueryPlanError, plan_from_yaml
from literate.core.store import CorruptProjectError
from literate.core.store_api import Store


class RecordedSearch(BaseModel):
    """A query the person ran on the database's own site, with the records it returned."""

    model_config = ConfigDict(frozen=True)

    database: str
    """The database's label."""
    query: str
    retrieved: int
    searched_on: date | None = None
    recorded_by: str | None = None
    version: int
    """The query-help plan version it was read from."""


def recorded_searches(store: Store) -> tuple[tuple[RecordedSearch, ...], str | None]:
    """The latest query-help plan's queries with a recorded result, and why that plan could not
    be read (``None`` when it could, or when there is none). Never raises for a bad plan."""
    try:
        latest = store.read_latest(QUERY_HELP_KIND)
        plan = None if latest is None else plan_from_yaml(latest[1])
    except (QueryPlanError, CorruptProjectError) as exc:
        return (), str(exc)[:300]
    if latest is None or plan is None:
        return (), None
    found = tuple(
        RecordedSearch(
            database=DATABASES[q.database].label if q.database in DATABASES else q.database,
            query=q.query,
            retrieved=q.retrieved,
            searched_on=q.searched_on,
            recorded_by=q.recorded_by,
            version=latest[0],
        )
        for q in plan.queries
        if q.retrieved is not None
    )
    return found, None
