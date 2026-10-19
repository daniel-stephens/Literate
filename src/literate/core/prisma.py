"""PRISMA identification counts, computed from the log (SPEC §2 rule 3, backlog H2-5).

Nothing here is typed in by a person or a model. Every number comes from
``searches/<run_id>.json`` (the ``full`` runs of each plan whose results were approved and merged)
and from ``events.jsonl`` (``ingest.done`` for uploads, ``papers.merged`` for duplicates). Screening
and inclusion counts are added by the filter stage (H3); ``prisma.json`` and the diagram are H4-4.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.flow import PAPERS_MERGED, full_runs
from literate.core.models import SearchRun
from literate.core.queryplan import plan_from_yaml
from literate.core.store import ProjectStore

INGEST_DONE = "ingest.done"
"""The upload event (``literate.ingest.ingest.INGEST_DONE``; core does not import ingest)."""


class DatabaseCount(BaseModel):
    """One database's contribution: what it returned and what it reported as its total."""

    model_config = ConfigDict(frozen=True)

    database: str
    plan_version: int
    run_id: str
    status: str
    records: int
    """Records retrieved and screened for duplicates."""
    total: int | None
    """The database's own hit count for the query (``None`` if it gave none)."""
    reason: str | None = None


class Identification(BaseModel):
    """The identification box of a PRISMA flow diagram."""

    model_config = ConfigDict(frozen=True)

    databases: tuple[DatabaseCount, ...] = ()
    records_from_databases: int = 0
    records_from_uploads: int = 0
    duplicates_removed: int = 0
    records_after_duplicates_removed: int = 0


def identification(store: ProjectStore) -> Identification:
    """The identification counts of ``store``'s review so far."""
    events = store.read("events")
    uploads = {
        str(e.data["paper_id"]) for e in events if e.kind == INGEST_DONE and "paper_id" in e.data
    }
    merges = [e for e in events if e.kind == PAPERS_MERGED]
    databases: list[DatabaseCount] = []
    duplicates = 0
    added = 0
    for merge in merges:
        plan_version = int(merge.data["plan_version"])
        duplicates += int(merge.data.get("duplicates", 0))
        added += int(merge.data.get("added", 0))
        databases.extend(
            DatabaseCount(
                database=run.database,
                plan_version=plan_version,
                run_id=run.run_id,
                status=run.status,
                records=len(run.records),
                total=run.total,
                reason=run.reason,
            )
            for run in plan_runs(store, plan_version)
        )
    from_databases = sum(d.records for d in databases)
    return Identification(
        databases=tuple(databases),
        records_from_databases=from_databases,
        records_from_uploads=len(uploads),
        duplicates_removed=duplicates,
        records_after_duplicates_removed=len(uploads) + added,
    )


def plan_runs(store: ProjectStore, plan_version: int) -> list[SearchRun]:
    """The newest full run of each query of ``plan_version``, in the plan's order.

    A query whose run failed and was retried counts once, by its last run.
    """
    # later ids win; keyed by database because a plan has one query per database (QueryPlan)
    newest = {run.database: run for run in full_runs(store, plan_version)}
    plan = plan_from_yaml(store.read_version("query_plan", plan_version))
    return [newest[q.database] for q in plan.queries if q.database in newest]
