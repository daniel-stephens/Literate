"""Route group H10-4a of ``docs/port/routes.md``: projects, status, checkpoints, runs, jobs, events.

Each handler wraps the function of :mod:`literate.api.projects`;
only the declaration (path, status, how the body and query are read) is Django's.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest, StreamingHttpResponse
from ninja import NinjaAPI, Query, Status

from literate.api import projects as routes
from literate.api.context import ApiContext
from literate.api.projects import GoBack, HumanAction, NewProject, RunAgent, SendBack
from literate.core.models import Event
from literate_server import members
from literate_server.routes import attempts
from literate_server.store.models import Project

log = logging.getLogger(__name__)

stream_clock: Callable[[], float] = time.monotonic
"""The clock an event stream's re-check of the session and membership reads (a test sets it)."""


async def _on_request_thread(read: Callable[[int], list[tuple[int, Event]]], after: int) -> Any:
    """Run a store read on the request's own thread and close that thread's connection after it,
    so a followed stream holds no Postgres connection between its polls."""

    def read_and_close(after: int) -> list[tuple[int, Event]]:
        try:
            return read(after)
        finally:
            connection.close()

    return await sync_to_async(read_and_close, thread_sensitive=True)(after)


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the group's routes to ``api``, over ``ctx``."""

    @api.post("/projects", response={201: dict[str, Any]})
    def create_project(request: HttpRequest, body: NewProject) -> Status[dict[str, Any]]:
        """Create a project and submit its settings for the person's approval (like ``new``)."""
        created = routes.create_project(ctx, body)
        try:
            members.add_member(body.slug, request.user, members.OWNER)  # H12-2: the creator owns it
        except Exception:
            log.exception("project %s was created without an owner: run addmember", body.slug)
            raise
        return Status(201, created)

    @api.get("/projects")
    def list_projects(request: HttpRequest) -> dict[str, Any]:
        """The slugs of the projects the caller is a member of (every project for a superuser),
        and ``attempt_of``: for each listed attempt, the slug of the project it came from."""
        listed = routes.list_projects(ctx)
        shown = members.visible(request.user, listed["projects"])
        return {**listed, "projects": shown, "attempt_of": attempts.parents(shown)}

    @api.get("/projects/{slug}/flow")
    def flow(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The review's progress from library to report, each count with its paper ids."""
        return routes.flow(ctx, slug)

    @api.get("/projects/{slug}")
    def status(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Where the project is and what it has done and spent (like ``status --json``), and the
        caller's ``role`` in it (H12-2b), so the web UI can hide what that role may not do, and
        the project it is an attempt of (``attempt_of``: ``{"slug", "point"}`` or ``None``,
        H13-4a)."""
        found = routes.status(ctx, slug)
        came_from = attempts.attempt_of(Project.objects.get(slug=slug))
        return {**found, "role": request.role, "attempt_of": came_from}  # type: ignore[attr-defined]

    @api.get("/projects/{slug}/progress/{checkpoint}")
    def progress(request: HttpRequest, slug: str, checkpoint: str) -> dict[str, Any]:
        """Papers done and papers there are at a checkpoint, counted from the log (H13-3)."""
        return routes.progress(ctx, slug, checkpoint)

    @api.get("/projects/{slug}/checkpoints/{checkpoint}")
    def show(request: HttpRequest, slug: str, checkpoint: str) -> dict[str, Any]:
        """The latest draft of a checkpoint (like ``show --json``)."""
        return routes.show(ctx, slug, checkpoint)

    @api.post("/projects/{slug}/checkpoints/{checkpoint}/approve")
    def approve(request: HttpRequest, slug: str, checkpoint: str, body: HumanAction) -> Any:
        """Approve the checkpoint awaiting review, as a person; the only way a stage advances."""
        return routes.approve(ctx, slug, checkpoint, body)

    @api.post("/projects/{slug}/checkpoints/{checkpoint}/send-back")
    def send_back(request: HttpRequest, slug: str, checkpoint: str, body: SendBack) -> Any:
        """Send the draft awaiting review back to its agent with a note."""
        return routes.send_back(ctx, slug, checkpoint, body)

    @api.post("/projects/{slug}/go-back")
    def go_back(request: HttpRequest, slug: str, body: GoBack) -> dict[str, Any]:
        """Return the review to an earlier checkpoint, which awaits the person's review again."""
        return routes.go_back(ctx, slug, body)

    # matches …/scoping/run too: see ROUTE_MODULES on the order of modules
    @api.post("/projects/{slug}/checkpoints/{checkpoint}/run", response={202: dict[str, Any]})
    def run_agent_job(
        request: HttpRequest, slug: str, checkpoint: str, body: RunAgent
    ) -> Status[dict[str, Any]]:
        """Run a later checkpoint's agent (or the approved queries) as a background job."""
        return Status(202, routes.run_agent_job(ctx, slug, checkpoint, body))

    @api.post("/projects/{slug}/checkpoints/{checkpoint}/submit")
    def submit_manual(
        request: HttpRequest, slug: str, checkpoint: str, body: HumanAction
    ) -> dict[str, Any]:
        """Submit ``filter``, ``review`` or ``gather.upload`` done by people, like ``submit``."""
        return routes.submit_manual(ctx, slug, checkpoint, body)

    @api.post("/projects/{slug}/merges")
    def retry_merges(request: HttpRequest, slug: str, body: HumanAction) -> dict[str, Any]:
        """Retry library merges that failed after an approval, like ``literate merge``."""
        return routes.retry_merges(ctx, slug, body)

    @api.get("/projects/{slug}/jobs/{job_id}")
    def job_status(request: HttpRequest, slug: str, job_id: str) -> dict[str, Any]:
        """A job's state (``running``, ``done`` or ``failed``) and, once finished, its result."""
        return routes.job_status(ctx, slug, job_id)

    @api.get("/projects/{slug}/events")
    def events(
        request: HttpRequest,
        slug: str,
        after: int | None = Query(None, ge=0),  # type: ignore[type-arg]
        follow: bool = True,
        new_only: bool = False,
    ) -> StreamingHttpResponse:
        """Every event as server-sent events, then new ones as they are recorded (where it starts:
        :func:`~literate.api.projects.event_start`).

        The body is an async generator, so the stream needs the ASGI server (uvicorn, as ``make
        server`` and the compose files run it): under WSGI Django would collect a followed
        stream, which never ends, before sending anything."""
        store = ctx.store(slug)  # 404 before the stream starts
        last_event_id = request.headers.get("Last-Event-ID")
        start = routes.event_start(store, after, new_only, last_event_id)
        response = StreamingHttpResponse(
            routes.event_stream(
                store,
                start,
                follow,
                read=_on_request_thread,
                still_allowed=members.StreamGuard(request, slug, clock=stream_clock),
            ),
            content_type="text/event-stream",
        )
        response["Cache-Control"] = "no-cache"
        return response
