"""The HTTP API for the scoping web UI (SPEC §3.9 API, backlog H1-4).

:func:`create_app` builds a FastAPI app over the same :class:`~literate.core.flow.ProjectFlow` the
CLI drives, so the approval rule stays in the stage machine (SPEC §2 rule 1): the only routes that
change a checkpoint are approve, send-back and edit, and each needs a person's id. Responses carry
the same facts as the CLI's ``--json`` output. ``GET /projects/{slug}/events`` streams
``events.jsonl`` as server-sent events, so anything the CLI or an agent records shows up in the UI.

Errors are JSON ``{"detail": <message>}``: 404 for an unknown project, 409 for a refused
transition, 422 for invalid input, 500 for a store that cannot be read or written (a corrupt file,
a disk error).

FastAPI runs these routes on a thread pool, so every route that writes holds its project's lock:
two approvals sent at once are decided one after the other, and the second is refused by the
machine. The status route takes the lock too, because building the machine can repair
``project.yaml`` from ``events.jsonl``; reads that build no machine (drafts, chat,
events) take none.
Independently, ``ProjectStore.update_meta`` re-reads ``project.yaml`` before merging, so a store
opened earlier can never write stale fields back. One local user (SPEC §4): no
authentication; ``literate serve`` binds to 127.0.0.1. Later stages add routes here (H5-1).
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from literate import __version__
from literate.core.brief import BriefMissingError
from literate.core.flow import ProjectFlow
from literate.core.machine import StageMachine, TransitionError
from literate.core.paths import InvalidNameError, projects_root, validate_slug
from literate.core.protocol import ProtocolError
from literate.core.review_types import UnknownBundleError
from literate.core.stages import CHECKPOINTS, is_checkpoint
from literate.core.store import (
    DocumentKind,
    ProjectExistsError,
    ProjectNotFoundError,
    ProjectStore,
    StoreError,
    UnknownRecordError,
)

API_ACTOR = "literate-api"
"""The ``by`` on the project-creation transitions the API makes itself (never approvals)."""
POLL_SECONDS = 0.5
"""How often the event stream looks for new lines in ``events.jsonl``."""


class NewProject(BaseModel):
    """Body of ``POST /projects``."""

    slug: str
    name: str = Field(min_length=1, pattern=r"\S")
    review_type: str
    settings_bundle: str | None = None


class HumanAction(BaseModel):
    """Body of approve: the person's id (no default: an approval must name a person)."""

    by: str


class SendBack(HumanAction):
    """Body of send-back: the person's id and what the agent should change."""

    note: str = Field(min_length=1, pattern=r"\S")


class ProtocolEdit(HumanAction):
    """Body of the scoping edit: the person's id and the edited protocol (YAML)."""

    text: str = Field(min_length=1)


def create_app(projects_dir: Path | None = None) -> FastAPI:
    """The API app for the projects under ``projects_dir`` (default: ``projects_root()``)."""
    root = projects_dir if projects_dir is not None else projects_root()
    app = FastAPI(title="LITERATE", version=__version__)

    @app.exception_handler(ProjectNotFoundError)
    async def _not_found(request: Request, exc: ProjectNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(TransitionError)
    async def _refused(request: Request, exc: TransitionError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ProjectExistsError)
    async def _exists(request: Request, exc: ProjectExistsError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    for error in (UnknownRecordError, InvalidNameError, UnknownBundleError, ProtocolError):

        @app.exception_handler(error)
        async def _invalid(request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(StoreError)
    async def _store_failed(request: Request, exc: StoreError) -> JSONResponse:
        # a corrupt project or a disk error: not the caller's input
        return JSONResponse({"detail": str(exc)}, status_code=500)

    @app.exception_handler(BriefMissingError)
    async def _no_brief(request: Request, exc: BriefMissingError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    locks: dict[str, threading.Lock] = {}
    locks_guard = threading.Lock()

    @contextmanager
    def writing(slug: str) -> Iterator[None]:
        """Hold the project's lock for one write: check-and-append in the machine stays atomic."""
        with locks_guard:
            lock = locks.setdefault(slug, threading.Lock())
        with lock:
            yield

    def flow(slug: str) -> ProjectFlow:
        return ProjectFlow(ProjectStore.open(root, slug))

    @app.post("/projects", status_code=201)
    def create_project(body: NewProject) -> dict[str, Any]:
        """Create a project and submit its settings for the person's approval (like ``new``)."""
        validate_slug(body.slug)  # no lock is created for a name that cannot be a project
        with writing(body.slug):
            created = ProjectFlow.create(
                root,
                body.slug,
                body.name,
                body.review_type,
                body.settings_bundle or body.review_type,
                by=API_ACTOR,
            )
            return status_view(created.store)

    @app.get("/projects")
    def list_projects() -> dict[str, Any]:
        """The slugs of every project."""
        return {"projects": ProjectStore.list_projects(root)}

    @app.get("/projects/{slug}")
    def status(slug: str) -> dict[str, Any]:
        """Where the project is and what it has done and spent (like ``status --json``)."""
        with writing(slug):  # building the machine may repair project.yaml: serialise it
            return status_view(ProjectStore.open(root, slug))

    @app.get("/projects/{slug}/checkpoints/{checkpoint}")
    def show(slug: str, checkpoint: str) -> dict[str, Any]:
        """The latest draft of a checkpoint (like ``show --json``)."""
        return draft_view(ProjectStore.open(root, slug), _checkpoint(checkpoint))

    @app.post("/projects/{slug}/checkpoints/{checkpoint}/approve")
    def approve(slug: str, checkpoint: str, body: HumanAction) -> dict[str, Any]:
        """Approve the checkpoint awaiting review, as a person; the only way a stage advances."""
        with writing(slug):
            project = flow(slug)  # built under the lock: it replays the log it will write to
            brief_version = project.approve(_checkpoint(checkpoint), by=body.by)
        return {
            "approved": checkpoint,
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
            "done": project.machine.is_done,
            "brief_version": brief_version,
        }

    @app.post("/projects/{slug}/checkpoints/{checkpoint}/send-back")
    def send_back(slug: str, checkpoint: str, body: SendBack) -> dict[str, Any]:
        """Send the draft awaiting review back to its agent with a note."""
        with writing(slug):
            project = flow(slug)
            project.send_back(_checkpoint(checkpoint), body.note, by=body.by)
        return {
            "sent_back": checkpoint,
            "checkpoint": project.machine.current_checkpoint,
            "status": project.machine.status,
            "note": body.note,
        }

    @app.put("/projects/{slug}/checkpoints/scoping/protocol")
    def edit_protocol(slug: str, body: ProtocolEdit) -> dict[str, Any]:
        """Replace the scoping draft with the person's edited protocol (like ``edit``)."""
        with writing(slug):
            project = flow(slug)
            version = project.edit_protocol(body.text, by=body.by)
        return {
            "edited": "scoping",
            "protocol_version": version,
            "status": project.machine.status,
        }

    @app.get("/projects/{slug}/chat")
    def chat_history(slug: str, limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        """The most recent chat messages, oldest first."""
        messages = ProjectStore.open(root, slug).read("chat")[-limit:]
        return {"messages": [m.model_dump(mode="json") for m in messages]}

    @app.get("/projects/{slug}/events")
    def events(
        slug: str,
        after: int | None = Query(default=None, ge=0),
        follow: bool = True,
        last_event_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        """Every event as server-sent events, then new ones as they are recorded."""
        store = ProjectStore.open(root, slug)  # 404 before the stream starts
        start = after
        if start is None and last_event_id is not None:
            try:
                start = max(0, int(last_event_id))
            except ValueError:
                start = None  # an id this server never sent: replay from the start
        return StreamingResponse(
            _event_stream(store.path / "events.jsonl", start or 0, follow),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    return app


def status_view(store: ProjectStore) -> dict[str, Any]:
    """The facts of ``literate status --json``."""
    machine = StageMachine(store)
    return {
        "slug": store.slug,
        "name": store.meta.name,
        "review_type": store.meta.review_type,
        "settings_bundle": store.meta.settings_bundle,
        "protocol_version": store.meta.protocol_version,
        "checkpoint": machine.current_checkpoint,
        "status": machine.status,
        "done": machine.is_done,
        "papers": len(store.list_papers()),
        "decisions": len(store.read("decisions")),
        "answers": len(store.read("answers")),
        "spent_usd": sum(c.usd for c in store.read("costs")),
        "send_back_notes": machine.send_back_notes(machine.current_checkpoint),
    }


def draft_view(store: ProjectStore, checkpoint: str) -> dict[str, Any]:
    """The facts of ``literate show --json`` for ``checkpoint``."""
    view: dict[str, Any] = {"slug": store.slug, "checkpoint": checkpoint}
    if checkpoint == "project":
        view.update(
            name=store.meta.name,
            review_type=store.meta.review_type,
            settings=store.settings.model_dump(),
        )
        return view
    kind: DocumentKind = "protocol" if checkpoint == "scoping" else "brief"
    if checkpoint != "scoping":
        view["note"] = f"{checkpoint} has no draft format yet; showing the latest brief"
    latest = store.read_latest(kind)
    if latest is None:
        view["version"] = None
        return view
    view.update(document=kind, version=latest[0], text=latest[1])
    return view


def _checkpoint(name: str) -> str:
    if not is_checkpoint(name) or name == "done":
        expected = ", ".join(c for c in CHECKPOINTS if c != "done")
        raise InvalidNameError(f"unknown checkpoint {name!r}; expected one of {expected}")
    return name


def _sse(index: int, line: str) -> str:
    try:
        kind = str(json.loads(line).get("kind", "event"))
    except (json.JSONDecodeError, AttributeError):
        kind = "event"
    return f"id: {index}\nevent: {kind}\ndata: {line}\n\n"


async def _event_stream(path: Path, after: int, follow: bool) -> AsyncIterator[str]:
    """Lines of ``events.jsonl`` after line ``after`` (ids are 1-based line numbers), then new ones.

    The file is read as bytes and only complete lines are decoded, so a poll that lands in the
    middle of a write (even inside a multi-byte character) just waits for the rest. Blank lines
    keep their number but are not sent. With ``follow`` false the stream ends after the lines
    already there.
    """
    line_number = 0
    offset = 0
    pending = b""
    while True:
        if path.exists():
            with path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read()
                offset = handle.tell()
            *complete, pending = (pending + chunk).split(b"\n")
            for raw in complete:
                line_number += 1
                line = raw.decode("utf-8", errors="replace")
                if line_number > after and line.strip():
                    yield _sse(line_number, line)
        if not follow:
            return
        await asyncio.sleep(POLL_SECONDS)
