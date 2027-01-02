"""Query help in Gather (#958, SPEC §3.8): the query agent drafts one query per database for the
person to run there themselves. No database is called here, with searching on or off.

The contract, as SPEC §3.8 "Query help" gives it (the rows of ``docs/port/routes.md`` come
with the handlers, #961):

``GET /projects/{slug}/query-help`` (read, at any time)
    :class:`QueryHelpView`: the databases on offer, the latest plan or ``null``, and why the latest
    draft failed, if it did (#1003).
``POST /projects/{slug}/query-help/run`` (write, 202 with the job)
    :class:`DraftQueries`: draft a plan for the picked databases, or revise the latest one. A
    revision starts from the saved plan's concepts and keywords and keeps every query a person
    wrote (#595's rules, :func:`~literate.core.queryplan.keep_own_queries`).
``PUT /projects/{slug}/query-help`` (write, 200)
    :class:`QueryHelpEdit`: the person's edits, saved as the next version at once (no job, no
    LLM). A 409 when ``base_version`` is not the latest version.

Writes are taken at ``gather.upload`` only, as imports are, and are refused (409) while a job of
the project is queued or running. A query-help plan is its own versioned file
(``searches/help.vNNN.yaml``), never ``gather.search``'s plan.

- A draft or revision never moves the stage machine, also when it fails: a library drafting or
  awaiting review is the same after the job, so optional help cannot hold up its approval.
- ``databases`` (the picks) are the databases the agent writes for. A revision with fewer picks
  drops the agent's queries on the unpicked ones and keeps every query a person wrote, picked or
  not. A ``PUT`` may add a query on any catalogue database; it does not change the picks.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from literate.api import jobs
from literate.api.context import ApiContext, InputError
from literate.api.gather import PlanEdit
from literate.api.projects import start_job
from literate.core.databases import DATABASES, DatabaseInfo
from literate.core.jobs import JOB_FAILED, JOB_STARTED
from literate.core.machine import ApprovalError, TransitionError
from literate.core.models import Event
from literate.core.queryplan import QueryPlanError
from literate.stages.query_help import (
    CHECKPOINT,
    DRAFTED,
    FAILED,
    check_writable,
    latest_help,
    picked,
    save_query_help,
)

NOT_RUN_HERE = (
    "No query is run here: run each one on its database's own site, record how many records it "
    "returned under it, then upload the papers you found."
)
"""Said with every plan: query help writes queries; it never checks them in a database."""


class DraftQueries(BaseModel):
    """Body of ``POST …/query-help/run``: the databases to draft for and the person's
    instructions (a revision's "what to change")."""

    model_config = ConfigDict(extra="forbid")

    databases: list[str] = Field(min_length=1)
    """Ids of :data:`~literate.core.databases.DATABASES`, stored in the plan as its picks; an
    unknown or repeated id is refused (422) before any job."""
    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None

    @field_validator("databases")
    @classmethod
    def _known_once(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - DATABASES.keys())
        if unknown:
            raise ValueError(f"unknown database {', '.join(unknown)}")
        if len(set(value)) != len(value):
            raise ValueError("a database is picked twice")
        return value


class QueryHelpEdit(PlanEdit):
    """Body of ``PUT …/query-help``: the plan edit of ``gather.search`` (queries changed, added
    or removed, and the whole list of concepts when given) plus the version it was made on."""

    base_version: int = Field(ge=1)


class PlanVersion(BaseModel):
    """The latest plan as :class:`QueryHelpView` gives it: the
    :class:`~literate.core.queryplan.QueryPlan` fields (each query's ``check`` is ``null``),
    with its version."""

    version: int = Field(ge=1)
    plan: dict[str, Any]
    """A :class:`~literate.core.queryplan.QueryPlan` as JSON: ``concepts``, ``queries``,
    ``perspectives``, ``notes``, ``databases`` (the picks) and ``by`` (who wrote the version)."""


class QueryHelpView(BaseModel):
    """Body of ``GET …/query-help``."""

    databases: list[DatabaseInfo]
    """Every database on offer, in order; labels and notes live only here."""
    plan: PlanVersion | None
    """The latest plan, or ``None`` before the first draft."""
    not_run_here: str = NOT_RUN_HERE
    can_write: bool
    """Whether drafting and saving are taken now (the project is at ``gather.upload``)."""
    last_failure: str | None = None
    """Why the latest draft failed, also one that ended while the page was closed (#1003);
    ``None`` when it went well, when none ran, and from the moment a new draft starts."""


DRAFT_JOB: Final = "draft queries"
"""The name of a query-help draft's job, in its ``job.*`` events and the project status."""


def last_failure(events: Iterable[Event]) -> str | None:
    """Why the latest query-help draft failed, from the event log, or ``None``.

    A failed run (``query_help.failed``) and a draft job that failed outright (``job.failed``,
    such as a run refused before the agent started, or a worker that stopped) set it; a draft
    job starting or a plan drafted clears it. A ``job.failed`` after its run already ended with
    ``query_help.drafted`` or ``query_help.failed`` (a worker that stopped in between) changes
    nothing. A person's saved edits leave it as it is.
    """
    reason: str | None = None
    settled = False  # the run already said how it ended: a later job.failed is only the worker's
    for event in events:
        job = event.data.get("name") == DRAFT_JOB
        if event.kind == JOB_STARTED and job:
            reason, settled = None, False
        elif event.kind == DRAFTED:
            reason, settled = None, True
        elif event.kind == FAILED:
            reason, settled = str(event.data.get("reason") or "the draft failed"), True
        elif event.kind == JOB_FAILED and job and not settled:
            reason = str(event.data.get("error") or "the draft failed")
    return reason


def run_job(ctx: ApiContext, slug: str, body: DraftQueries) -> dict[str, Any]:
    """``POST /query-help/run`` (202): draft, or revise, the query-help plan with the agent, as
    a job. Refusals come before the job: not at ``gather.upload`` or no adopted protocol (409),
    an unknown database or runtime (422), a job already running (409)."""
    with ctx.writing(slug):
        flow = ctx.flow(slug)
        check_writable(flow)
        try:
            databases = picked(body.databases)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        ctx.runtime_for(flow.store, body.runtime, body.model, task="scoping")  # 422 before the job
        args = jobs.choice(body.runtime, body.model, request=body.request, databases=databases)
        return start_job(ctx, flow.store, DRAFT_JOB, jobs.QUERY_HELP_RUN, args, stage=CHECKPOINT)


def view(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /query-help``: the databases on offer and the latest plan, at any time.

    Raises:
        InputError: the latest plan cannot be read (422, with the reason).
    """
    with ctx.locked(slug):
        flow = ctx.flow(slug)
        try:
            saved = latest_help(flow.store)
        except QueryPlanError as exc:
            raise InputError(f"the latest query plan cannot be read: {exc}") from exc
        try:
            check_writable(flow)
            can_write = True
        except TransitionError:
            can_write = False
        failure = last_failure(flow.store.read("events"))
    plan = (
        None
        if saved is None
        else PlanVersion(version=saved[0], plan=saved[1].model_dump(mode="json"))
    )
    answer = QueryHelpView(
        databases=list(DATABASES.values()), plan=plan, can_write=can_write, last_failure=failure
    )
    return answer.model_dump(mode="json")


def save(ctx: ApiContext, slug: str, body: QueryHelpEdit) -> dict[str, Any]:
    """``PUT /query-help``: the person's edits, saved as the next version at once. A 409 when
    ``base_version`` is not the latest version, or outside ``gather.upload``; a 422 for an edit
    the plan refuses or a ``by`` that is not a person's."""
    with ctx.writing(slug):
        try:
            version, plan = save_query_help(
                ctx.flow(slug),
                body.base_version,
                body.by,
                queries=[(q.database, q.query, q.was, q.add) for q in body.queries],
                remove=[(r.database, r.query) for r in body.remove],
                concepts=None
                if body.concepts is None
                else [(c.name, c.terms) for c in body.concepts],
                results=[(r.database, r.query, r.retrieved, r.searched_on) for r in body.results],
            )
        except (ApprovalError, QueryPlanError) as exc:
            raise InputError(str(exc)) from exc
    return {"version": version, "plan": plan.model_dump(mode="json")}
