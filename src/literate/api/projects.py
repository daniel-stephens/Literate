"""Route group H10-4a (``docs/port/routes.md``): projects, status, checkpoints, runs, jobs, events.

The logic of these routes; the Django server (``literate_server.routes.projects``) wraps these
functions in its route declarations, so the approval rule and every check stay in one place
(SPEC §2 rule 1, §3.10). Nothing here imports a web framework; errors are the exceptions
:data:`~literate.api.context.ERROR_STATUS` maps to a status.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field

from literate.api import jobs
from literate.api.context import ApiContext, InputError
from literate.core.flow import ProjectFlow, require_searching
from literate.core.machine import ApprovalError, StageMachine, TransitionError
from literate.core.model_changes import model_change_facts
from literate.core.models import Event
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.progress import stage_progress
from literate.core.stages import CHECKPOINTS, is_checkpoint
from literate.core.store_api import Store
from literate.core.synthesis_plan import require_plan
from literate.core.tasks import task_of_job
from literate.core.views import checkpoint_view
from literate.ingest.upload import UploadError, library_summary, submit_library

API_ACTOR = "literate-api"
"""The ``by`` on the project-creation transitions the API makes itself (never approvals)."""
POLL_SECONDS = 0.5
"""How often the event stream looks for new events."""
HEARTBEAT_SECONDS = 15.0
"""Quiet time after which a followed stream sends a ``ping``, so a client can tell it is alive."""
PING = "event: ping\ndata: \n\n"
"""The heartbeat: a named event without an id, so the browser's ``Last-Event-ID`` is unchanged."""
RUNNABLE = ("gather.search", "gather.snowball", "filter", "review", "synthesis")
"""Checkpoints the generic run route takes; ``scoping`` has its own route (question files). The
two search steps are refused with the reason they were taken out (#973,
:func:`~literate.core.flow.require_searching`), not as unknown."""


class NewProject(BaseModel):
    """Body of ``POST /projects``."""

    slug: str
    name: str = Field(min_length=1, pattern=r"\S")
    review_type: str
    settings_bundle: str | None = None


class HumanAction(BaseModel):
    """Body of approve: the person's id (no default: an approval must name a person)."""

    by: str


class GoBack(HumanAction):
    """Body of go-back: the person's id, the earlier checkpoint and why."""

    to: str
    note: str = ""


class SendBack(HumanAction):
    """Body of send-back: the person's id and what the agent should change."""

    note: str = Field(min_length=1, pattern=r"\S")


class RunAgent(BaseModel):
    """Body of a run at a later checkpoint: like ``literate run <slug> <checkpoint>``."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None
    max_papers: int | None = Field(default=None, ge=1)
    """For ``filter`` and ``review`` only: the most papers one run tries."""


def checkpoint_name(name: str) -> str:
    """``name`` if it is a checkpoint a route can name (not ``done``); else a 422."""
    if not is_checkpoint(name) or name == "done":
        expected = ", ".join(c for c in CHECKPOINTS if c != "done")
        raise InvalidNameError(f"unknown checkpoint {name!r}; expected one of {expected}")
    return name


def status_view(store: Store) -> dict[str, Any]:
    """The facts of ``literate status --json``."""
    machine = StageMachine(store)
    costs = store.read("costs")
    return {
        "slug": store.slug,
        "name": store.meta.name,
        "review_type": store.meta.review_type,
        "settings_bundle": store.meta.settings_bundle,
        "protocol_version": store.meta.protocol_version,
        "checkpoint": machine.current_checkpoint,
        "checkpoints": list(machine.checkpoints),
        "status": machine.status,
        "done": machine.is_done,
        "papers": len(store.list_papers()),
        "decisions": len(store.read("decisions")),
        "answers": len(store.read("answers")),
        "spent_usd": sum(c.usd for c in costs),
        "model_changes": model_change_facts(costs),
        "send_back_notes": machine.send_back_notes(machine.current_checkpoint),
        "failure_reason": machine.failure_reason(),
        # always False since searching was taken out (#973); the web still reads it until #974
        "search": False,
        "failed_merges": [
            f"{key} {version}" for key, version in ProjectFlow(store).pending_merges()
        ],
    }


def draft_view(store: Store, checkpoint: str) -> dict[str, Any]:
    """The facts of ``literate show --json`` for ``checkpoint`` (:func:`checkpoint_view`)."""
    return checkpoint_view(store, checkpoint).facts


# ---- the routes ----------------------------------------------------------------------------------


def create_project(ctx: ApiContext, body: NewProject) -> dict[str, Any]:
    """``POST /projects`` (201): create a project and submit its settings for the person's
    approval (like ``new``)."""
    validate_slug(body.slug)  # no lock is taken for a name that cannot be a project
    with ctx.writing(body.slug):
        created = ProjectFlow.create(
            ctx.root,
            body.slug,
            body.name,
            body.review_type,
            body.settings_bundle or body.review_type,
            by=API_ACTOR,
            store_type=ctx.store_type,
        )
        return status_view(created.store)


def list_projects(ctx: ApiContext) -> dict[str, Any]:
    """``GET /projects``: the slugs of every project."""
    return {"projects": ctx.store_type.list_projects(ctx.root)}


def status(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /projects/{slug}``: where the project is, what it has done and spent, and the ``job``
    running for it (``None`` when there is none), while which the server refuses writes."""
    validate_slug(slug)  # no lock is taken for a name that cannot be a project
    with ctx.locked(slug):  # building the machine may repair the project's meta: serialise it
        view = status_view(ctx.store(slug))
        # read after the stage: a draft ready for the person never comes with a job missed
        return {**view, "job": ctx.projects.running(slug)}


def show(ctx: ApiContext, slug: str, checkpoint: str) -> dict[str, Any]:
    """``GET /projects/{slug}/checkpoints/{checkpoint}``: the checkpoint's latest draft."""
    return draft_view(ctx.store(slug), checkpoint_name(checkpoint))


def progress(ctx: ApiContext, slug: str, checkpoint: str) -> dict[str, Any]:
    """``GET /projects/{slug}/progress/{checkpoint}``: papers done and papers there are at the
    checkpoint, counted from the log (H13-3); ``progress`` is ``None`` for a checkpoint with no
    per-paper work or one the review's type does not use."""
    found = stage_progress(ctx.store(slug), checkpoint_name(checkpoint))
    return {"progress": None if found is None else found.model_dump()}


def approve(ctx: ApiContext, slug: str, checkpoint: str, body: HumanAction) -> dict[str, Any]:
    """``POST …/approve``: approve the checkpoint awaiting review, as a person; the only way a
    stage advances."""
    with ctx.writing(slug):
        project = ctx.flow(slug)  # built under the lock: it replays the log it will write to
        brief_version = project.approve(checkpoint_name(checkpoint), by=body.by)
    return {
        "approved": checkpoint,
        "checkpoint": project.machine.current_checkpoint,
        "status": project.machine.status,
        "done": project.machine.is_done,
        "brief_version": brief_version,
    }


def send_back(ctx: ApiContext, slug: str, checkpoint: str, body: SendBack) -> dict[str, Any]:
    """``POST …/send-back``: send the draft awaiting review back to its agent with a note."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        project.send_back(checkpoint_name(checkpoint), body.note, by=body.by)
    return {
        "sent_back": checkpoint,
        "checkpoint": project.machine.current_checkpoint,
        "status": project.machine.status,
        "note": body.note,
    }


def go_back(ctx: ApiContext, slug: str, body: GoBack) -> dict[str, Any]:
    """``POST /projects/{slug}/go-back``: return the review to an earlier checkpoint, which
    awaits the person's review again."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        project.go_back(body.to, body.note.strip(), by=body.by)
    return {
        "checkpoint": project.machine.current_checkpoint,
        "status": project.machine.status,
    }


def start_job(
    ctx: ApiContext,
    store: Store,
    name: str,
    kind: str,
    args: dict[str, Any],
    *,
    stage: str,
) -> dict[str, Any]:
    """Start the job kind ``kind`` (:mod:`literate.api.jobs`) with JSON ``args`` on the server's
    job manager, its events named ``name`` under ``stage``; the project is busy until it ends.
    Call under ``ctx.writing(slug)``, after every check.

    An agent kind (its ``args`` name a runtime, model or connection, as
    :func:`~literate.api.jobs.choice` makes them) has its runtime built here first, so a run that
    cannot start (no model connection on a server that runs no model of its own, #990; a missing
    key) is refused before anything is queued."""
    if {"runtime", "model", "connection"} & args.keys():
        if args.get("connection") is not None:
            ctx.runtime_for(store, args.get("runtime"), args.get("model"), args["connection"])
        else:
            ctx.runtime_for(
                store, args.get("runtime"), args.get("model"), task=task_of_job(kind, args)
            )
    job_id = ctx.projects.start(store, name, kind, args, stage=stage, runtime_for=ctx.runtime_for)
    return {"job_id": job_id}


def run_agent_job(ctx: ApiContext, slug: str, checkpoint: str, body: RunAgent) -> dict[str, Any]:
    """``POST …/{checkpoint}/run`` (202): run a later checkpoint's agent as a background job.
    Checks run under the write lock before anything is written; ``gather.search`` and
    ``gather.snowball`` are always refused (409, #973)."""
    checkpoint = checkpoint_name(checkpoint)
    if checkpoint == "scoping":  # defensive: the scoping route is registered first
        raise InputError("run scoping with POST /projects/{slug}/checkpoints/scoping/run")
    if checkpoint not in RUNNABLE:
        raise InputError(f"{checkpoint} has no agent to run; a person completes it")
    with ctx.writing(slug):
        project = ctx.flow(slug)  # 404 for an unknown project, before input checks
        require_searching(checkpoint)
        if body.max_papers is not None and checkpoint not in ("filter", "review"):
            raise InputError("max_papers is for filter and review only")
        machine = project.machine
        # "approved" cannot match here (approval moves the project on); kept as a guard
        if machine.current_checkpoint != checkpoint or machine.status in (
            "awaiting_review",
            "approved",
        ):
            raise TransitionError(
                f"cannot run {checkpoint}: the project is at {machine.current_checkpoint} "
                f"({machine.status})"
            )
        if checkpoint == "synthesis":
            require_plan(project.store)  # H8-6: systematic reviews need an approved plan
        task = task_of_job("checkpoint.run", {"checkpoint": checkpoint})
        ctx.runtime_for(project.store, body.runtime, body.model, task=task)  # 422 before the job
        args = jobs.choice(
            body.runtime,
            body.model,
            checkpoint=checkpoint,
            request=body.request,
            max_papers=body.max_papers,
        )
        return start_job(
            ctx, project.store, f"run {checkpoint}", jobs.CHECKPOINT_RUN, args, stage=checkpoint
        )


def submit_manual(ctx: ApiContext, slug: str, checkpoint: str, body: HumanAction) -> dict[str, Any]:
    """``POST …/{checkpoint}/submit``: submit ``filter`` or ``review`` done by people alone, or
    ``gather.upload`` with the papers already in the library, like ``literate submit``."""
    checkpoint = checkpoint_name(checkpoint)
    if checkpoint not in ("filter", "review", "gather.upload"):
        raise InputError(
            f"only filter, review and gather.upload are submitted by hand, not {checkpoint}"
        )
    with ctx.writing(slug):
        project = ctx.flow(slug)
        if checkpoint == "gather.upload":
            try:
                report = submit_library(project, by=body.by)
            except ApprovalError as exc:  # a non-person id is a bad input (422), as on upload
                raise UploadError(str(exc)) from exc
            summary = library_summary(report.library_size)
        elif checkpoint == "filter":
            summary = project.submit_manual_filter(by=body.by)
        else:
            summary = project.submit_manual_review(by=body.by)
    return {"summary": summary, "status": project.machine.status}


def retry_merges(ctx: ApiContext, slug: str, body: HumanAction) -> dict[str, Any]:
    """``POST /projects/{slug}/merges``: retry library merges that failed after an approval,
    like ``literate merge``."""
    with ctx.writing(slug):  # refused while a job is running
        outcomes = ctx.flow(slug).retry_merges(by=body.by)
    return {
        "merges": [{"key": k, "version": v, "merged": ok} for k, v, ok in outcomes],
    }


def job_status(ctx: ApiContext, slug: str, job_id: str) -> dict[str, Any]:
    """``GET /projects/{slug}/jobs/{job_id}``: a job's state (``running``, ``done`` or
    ``failed``) and, once finished, its result."""
    ctx.store(slug)  # 404 for an unknown project
    return ctx.projects.status(slug, job_id)


# ---- the event stream ----------------------------------------------------------------------------


def event_start(store: Store, after: int | None, new_only: bool, last_event_id: str | None) -> int:
    """Where ``GET /projects/{slug}/events`` starts: after event ``after``; else after
    ``Last-Event-ID`` (what a browser sends when it reconnects, so nothing is missed); else, with
    ``new_only``, after the events already there (a UI that has just loaded the current state);
    else at the first event."""
    start = after
    if start is None and last_event_id is not None:
        try:
            start = max(0, int(last_event_id))
        except ValueError:
            start = None  # an id this server never sent: fall through
    if start is None and new_only:
        start = store.last_event_number()
    return start or 0


def sse(number: int, event: Event) -> str:
    """One server-sent event: the event's number as the id, its kind, and the record as JSON in
    the form the store writes it (sorted keys), so a valid event goes out as it was written."""
    line = json.dumps(event.model_dump(mode="json"), sort_keys=True)
    return f"id: {number}\nevent: {event.kind}\ndata: {line}\n\n"


ReadEvents = Callable[[Callable[[int], list[tuple[int, Event]]], int], Awaitable[list[Any]]]
"""How the stream runs a store read off the event loop: ``asyncio.to_thread`` by default; the
Django server runs it on the request's own thread, whose connection is closed after each read."""


async def event_stream(
    store: Store,
    after: int,
    follow: bool,
    read: ReadEvents = asyncio.to_thread,
    still_allowed: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """The project's events after event ``after`` (ids are the store's event numbers), then new
    ones.

    :meth:`~literate.core.store_api.Store.read_events_since` gives only complete records, so a
    poll that lands in the middle of a write just waits for the rest; numbers it skips (a blank
    line, a record that does not validate) are not sent. With ``follow`` false the stream ends
    after the events already there; with it, a ``ping`` goes out after ``HEARTBEAT_SECONDS``
    without an event. ``still_allowed``, asked between polls of a followed stream, ends it when it
    answers false (the Django server's re-check of the session and membership, H12-2).
    """
    cursor = after
    quiet = 0.0
    while True:
        # off the event loop: a large log (or a database store) must not stall other requests
        for number, event in await read(store.read_events_since, cursor):
            cursor = number
            quiet = 0.0
            yield sse(number, event)
        if not follow or (still_allowed is not None and not await still_allowed()):
            return
        if quiet >= HEARTBEAT_SECONDS:
            quiet = 0.0
            yield PING
        await asyncio.sleep(POLL_SECONDS)
        quiet += POLL_SECONDS


def flow(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /projects/{slug}/flow``: the review's progress from library to report, each count
    with its ids (:func:`~literate.core.flowcounts.review_flow`)."""
    from literate.core.flowcounts import review_flow

    with ctx.locked(slug):
        return review_flow(ctx.store(slug)).model_dump(mode="json")
