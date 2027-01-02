"""Route group H10-4b of ``docs/port/routes.md``: scoping, protocol, attachments and chat.

Each handler wraps the function of :mod:`literate.api.scoping`;
only the declaration (path, status, how the body and query are read) is Django's.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest, StreamingHttpResponse
from ninja import NinjaAPI, Query, Status
from ninja.errors import HttpError

from literate.api import scoping as routes
from literate.api.context import ERROR_STATUS, ApiContext
from literate.api.projects import HumanAction
from literate.api.scoping import (
    ChatIn,
    ExploreIn,
    ProtocolAmend,
    ProtocolEdit,
    ReviseIn,
    RunAgentChoice,
    RunScoping,
    TalkIn,
    TryCriteria,
    UnderstandingEdit,
)
from literate.runtime.listen import listening

log = logging.getLogger(__name__)

CHUNK_BYTES = 64 * 1024
"""How much of an attachment's body one read takes."""


def _refusal_status(exc: BaseException) -> int | None:
    """The status the API answers ``exc`` with (:data:`ERROR_STATUS`), ``None`` for any other."""
    if isinstance(exc, HttpError):
        return exc.status_code
    for error, status in ERROR_STATUS.items():
        if isinstance(exc, error):
            return status
    return None


def _line(data: dict[str, Any]) -> bytes:
    # ASCII escapes: a lone surrogate from a half-streamed emoji cannot break the line (#1088 R1-5)
    return (json.dumps(data) + "\n").encode()


async def chat_lines(ctx: ApiContext, slug: str, body: ChatIn) -> AsyncIterator[bytes]:
    """One chat turn as NDJSON lines (#1088): ``{"text": ...}`` as the reply grows (``{"reset":
    ...}`` when the runtime starts it again), then ``{"done": <what POST /chat answers>}``, or
    ``{"error": ..., "status": ...}`` for a refusal, with nothing recorded, as ``/chat`` would
    answer it. The turn runs on the request's thread, as ``/chat`` does; a person who leaves does
    not stop it, so its reply is still recorded."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    sent = [""]  # the text already on its way; written on the turn's thread only

    def hear(text: str) -> None:
        before, sent[0] = sent[0], text
        item = {"text": text[len(before) :]} if text.startswith(before) else {"reset": text}
        if next(iter(item.values())) or "reset" in item:
            loop.call_soon_threadsafe(queue.put_nowait, item)

    def turn() -> dict[str, Any]:
        try:
            with listening(hear):
                return routes.chat(ctx, slug, body)
        finally:
            connection.close()  # as the event stream does: no connection held after the turn

    job = asyncio.ensure_future(sync_to_async(turn, thread_sensitive=True)())
    while True:
        heard = asyncio.ensure_future(queue.get())
        finished, _ = await asyncio.wait({heard, job}, return_when=asyncio.FIRST_COMPLETED)
        if heard in finished:
            yield _line(heard.result())
            continue
        heard.cancel()
        break
    while not queue.empty():
        yield _line(queue.get_nowait())
    try:
        answer = job.result()
    except Exception as exc:
        status = _refusal_status(exc)
        if status is None:
            log.error("chat stream for %s failed", slug, exc_info=exc)
            yield _line({"error": "Internal Server Error", "status": 500})
        else:
            yield _line({"error": str(exc), "status": status})
        return
    yield _line({"done": answer})


def _body_chunks(request: HttpRequest) -> Iterator[bytes]:
    """The request's raw body in chunks, read from its stream (``request.body`` would refuse a
    body over Django's ``DATA_UPLOAD_MAX_MEMORY_SIZE``, which is smaller than an attachment)."""
    while chunk := request.read(CHUNK_BYTES):
        yield chunk


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the group's routes to ``api``, over ``ctx``. Listed before H10-4a's module, whose
    ``…/{checkpoint}/run`` would otherwise take ``…/scoping/run``."""

    @api.put("/projects/{slug}/checkpoints/scoping/protocol")
    def edit_protocol(request: HttpRequest, slug: str, body: ProtocolEdit) -> dict[str, Any]:
        """Write the scoping protocol, or replace its draft, with the person's (like ``edit``)."""
        return routes.edit_protocol(ctx, slug, body)

    @api.post("/projects/{slug}/protocol/amendments")
    def amend(request: HttpRequest, slug: str, body: ProtocolAmend) -> dict[str, Any]:
        """Amend the adopted protocol after scoping is approved (like ``literate amend``)."""
        return routes.amend(ctx, slug, body)

    @api.get("/projects/{slug}/protocol/amendments")
    def list_amendments(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Every amendment of the protocol, oldest first."""
        return routes.list_amendments(ctx, slug)

    @api.get("/projects/{slug}/protocol/versions")
    def protocol_versions(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Every protocol version, how it came about and what each stage recorded under it."""
        return routes.protocol_versions(ctx, slug)

    @api.get("/projects/{slug}/protocol/versions/{version}")
    def protocol_version(request: HttpRequest, slug: str, version: int) -> dict[str, Any]:
        """One protocol version's text and, when it can be read, its structured form."""
        return routes.protocol_version(ctx, slug, version)

    @api.post("/projects/{slug}/checkpoints/scoping/run", response={202: dict[str, Any]})
    def run_scoping_job(
        request: HttpRequest, slug: str, body: RunScoping
    ) -> Status[dict[str, Any]]:
        """Start the scoping agent as a background job; follow it with the job route or events."""
        return Status(202, routes.run_scoping_job(ctx, slug, body))

    @api.post("/projects/{slug}/checkpoints/scoping/talk")
    def talk(request: HttpRequest, slug: str, body: TalkIn) -> dict[str, Any]:
        """One interview turn before the draft: the reply, the summary so far, and ``ready``."""
        return routes.talk(ctx, slug, body)

    @api.post("/projects/{slug}/checkpoints/scoping/open")
    def open_chat(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Post the interview's opening messages if the scoping chat has not started."""
        return routes.open_chat(ctx, slug)

    @api.post("/projects/{slug}/checkpoints/scoping/confirm")
    def confirm(request: HttpRequest, slug: str, body: HumanAction) -> dict[str, Any]:
        """The person agrees with the agent's restatement: the held question is posted."""
        return routes.confirm(ctx, slug, body)

    @api.get("/projects/{slug}/checkpoints/scoping/understanding")
    def understanding(request: HttpRequest, slug: str) -> dict[str, Any]:
        """What the scoping agent has understood in the interview, and whether it can draft."""
        return routes.understanding(ctx, slug)

    @api.put("/projects/{slug}/checkpoints/scoping/understanding")
    def edit_summary(request: HttpRequest, slug: str, body: UnderstandingEdit) -> dict[str, Any]:
        """The person changes, adds or removes one line of the interview's summary."""
        return routes.edit_summary(ctx, slug, body)

    @api.post("/projects/{slug}/checkpoints/scoping/revise", response={202: dict[str, Any]})
    def revise_job(request: HttpRequest, slug: str, body: ReviseIn) -> Status[dict[str, Any]]:
        """Revise the draft awaiting review from the person's message, as a background job."""
        return Status(202, routes.revise_job(ctx, slug, body))

    @api.post("/projects/{slug}/checkpoints/scoping/explore", response={202: dict[str, Any]})
    def explore_job(request: HttpRequest, slug: str, body: ExploreIn) -> Status[dict[str, Any]]:
        """Propose directions with search queries, as a background job; the stage does not move."""
        return Status(202, routes.explore_job(ctx, slug, body))

    @api.get("/projects/{slug}/checkpoints/scoping/directions")
    def directions(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The latest directions (``version`` is ``null`` when none were explored yet)."""
        return routes.directions(ctx, slug)

    @api.post(
        "/projects/{slug}/checkpoints/scoping/directions/{direction}/draft",
        response={202: dict[str, Any]},
    )
    def draft_direction(
        request: HttpRequest, slug: str, direction: str, body: RunAgentChoice
    ) -> Status[dict[str, Any]]:
        """Draft the protocol for one of the latest directions: a scoping run with it as request."""
        return Status(202, routes.draft_direction(ctx, slug, direction, body))

    @api.post("/projects/{slug}/checkpoints/scoping/criteria-trial", response={202: dict[str, Any]})
    def criteria_trial_job(
        request: HttpRequest, slug: str, body: TryCriteria
    ) -> Status[dict[str, Any]]:
        """Try the draft's criteria on the library's papers as a background job (H7-2a)."""
        return Status(202, routes.criteria_trial_job(ctx, slug, body))

    @api.get("/projects/{slug}/checkpoints/scoping/criteria-trial")
    def criteria_trial(request: HttpRequest, slug: str) -> dict[str, Any] | None:
        """The latest criteria trial and whether it tried the latest draft; ``null`` if none."""
        return routes.criteria_trial(ctx, slug)

    @api.post("/projects/{slug}/checkpoints/scoping/suggestions/{suggestion}/accept")
    def accept_suggestion_route(
        request: HttpRequest, slug: str, suggestion: str, body: HumanAction
    ) -> dict[str, Any]:
        """Move one suggestion into the draft awaiting review, as the person's new version."""
        return routes.accept_suggestion_route(ctx, slug, suggestion, body)

    @api.get("/projects/{slug}/attachments")
    def attachments(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The person's own documents for scoping, with the size of their text."""
        return routes.attachments(ctx, slug)

    @api.put("/projects/{slug}/attachments/{name}")
    def attach(request: HttpRequest, slug: str, name: str, by: str) -> dict[str, Any]:
        """Attach one document (the raw request body): PDF, .docx, .txt or .md. Its text is
        extracted now; a file without text is refused. Never added to the library."""
        routes.check_declared_size(name, request.headers.get("Content-Length"))
        data = routes.collect_capped(name, _body_chunks(request))
        return routes.attach(ctx, slug, name, data, by)

    @api.delete("/projects/{slug}/attachments/{name}")
    def detach(request: HttpRequest, slug: str, name: str, by: str) -> dict[str, Any]:
        """Remove an attachment; the agents no longer see it."""
        return routes.detach(ctx, slug, name, by)

    @api.post("/projects/{slug}/chat")
    def chat(request: HttpRequest, slug: str, body: ChatIn) -> dict[str, Any]:
        """One chat turn: the reply and any proposed command (a failed turn is ``ok: false``)."""
        return routes.chat(ctx, slug, body)

    @api.post("/projects/{slug}/chat/stream")
    def chat_stream(request: HttpRequest, slug: str, body: ChatIn) -> StreamingHttpResponse:
        """One chat turn with its reply streamed as NDJSON lines (:func:`chat_lines`, #1088). Like
        the event stream, the body is an async generator: it needs the ASGI server."""
        ctx.store(slug)  # 404 before the stream starts
        response = StreamingHttpResponse(
            chat_lines(ctx, slug, body), content_type="application/x-ndjson"
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"  # a proxy passes each line on at once
        return response

    @api.get("/projects/{slug}/chat")
    def chat_history(
        request: HttpRequest,
        slug: str,
        limit: int = Query(  # type: ignore[type-arg]
            routes.CHAT_HISTORY_DEFAULT, ge=1, le=routes.CHAT_HISTORY_MAX
        ),
    ) -> dict[str, Any]:
        """The most recent chat messages, oldest first."""
        return routes.chat_history(ctx, slug, limit)
