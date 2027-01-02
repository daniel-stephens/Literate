"""Route group H10-4b (``docs/port/routes.md``): scoping, protocol, attachments and chat.

The logic of these routes; the Django server (``literate_server.routes.scoping``) wraps these
functions in its route declarations, as for :mod:`literate.api.projects`. Nothing here imports a
web framework; errors are the exceptions :data:`~literate.api.context.ERROR_STATUS` maps to a
status.

``talk`` and ``chat`` make a paid call under the project's write lock; the store commits each
write as it is made, so the call's cost and ``agent.run`` records are kept when it fails.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from literate.api import jobs
from literate.api.context import ApiContext, InputError, RecordNotFoundError, refuse_nul
from literate.api.projects import HumanAction, start_job
from literate.core.amend import amend_protocol, amendments
from literate.core.answers import blind_papers
from literate.core.attachments import (
    MAX_ATTACHMENT_BYTES,
    add_attachment,
    list_attachments,
    remove_attachment,
)
from literate.core.decisions import DecisionError
from literate.core.directions import DirectionsError, directions_from_yaml, draft_request
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.protocol import ProtocolError, protocol_from_yaml
from literate.core.protocol_history import protocol_history
from literate.core.store import UnknownRecordError
from literate.stages.chat import MAX_MESSAGE, chat_turn, refuse_blind
from literate.stages.criteria_trial import check_trial, latest_criteria_trial
from literate.stages.interview import (
    EditError,
    chat_view,
    confirm_answer,
    edit_understanding,
    interview_ready,
    latest_understanding,
    open_interview,
    pending_question,
    question_limit,
    questions_asked,
    scoping_interview,
)
from literate.stages.scoping import (
    accept_suggestion,
    load_question_lists,
    start_revision,
)


class ProtocolEdit(HumanAction):
    """Body of the scoping edit: the person's id and the edited protocol (YAML)."""

    text: str = Field(min_length=1)


class ProtocolAmend(HumanAction):
    """Body of an amendment: the person's id, the amended protocol (YAML) and why, and the
    protocol version it was written against (``base_version``; #324). With it, an amendment of a
    version since replaced is refused (409) instead of undoing the newer one; older clients send
    none and are not checked."""

    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    base_version: int | None = Field(default=None, ge=1)


class TalkIn(BaseModel):
    """Body of an interview turn at scoping."""

    text: str = Field(max_length=4000)
    runtime: str | None = None
    model: str | None = None
    edit: datetime | None = None
    """The time of one of the person's earlier answers: ``text`` becomes its new wording, and the
    agent replies to the change (the conversation is not rewound)."""
    by: str | None = None
    """Who changes the answer; needed with ``edit`` (on the server, the logged-in user)."""


class UnderstandingEdit(HumanAction):
    """Body of a change to one line of the interview's summary: its label and new value (an
    empty value removes the line)."""

    label: str = Field(max_length=60)
    value: str = Field(max_length=400)


class ReviseIn(HumanAction):
    """Body of a revision: the person's message about the draft awaiting review."""

    text: str = Field(max_length=4000)
    runtime: str | None = None
    model: str | None = None


class RunScoping(BaseModel):
    """Body of the scoping run: like ``literate run scoping`` (question lists already uploaded)."""

    request: str = Field(default="", max_length=4000)
    question_files: list[str] = Field(default_factory=list, max_length=20)
    runtime: str | None = None
    model: str | None = None


class TryCriteria(BaseModel):
    """Body of a criteria trial: like ``literate try-criteria`` (H7-2a)."""

    runtime: str | None = None
    model: str | None = None


class ExploreIn(BaseModel):
    """Body of the explore route: what the person said, and optionally another runtime/model."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None


class RunAgentChoice(BaseModel):
    """Body of drafting a direction: optionally another runtime or model."""

    runtime: str | None = None
    model: str | None = None


class ChatIn(BaseModel):
    """Body of a chat message."""

    text: str
    paper: str | None = None
    """The id of the paper on the person's screen, when one is (the Review workspace, H5-12)."""
    runtime: str | None = None
    model: str | None = None


CHAT_HISTORY_DEFAULT = 50
"""How many chat messages ``GET /chat`` returns without ``limit``."""
CHAT_HISTORY_MAX = 500
"""The most chat messages one ``GET /chat`` returns."""


def _require_draftable(ctx: ApiContext, slug: str, what: str, hint: str = "") -> ProjectFlow:
    """The project's flow, if scoping can be drafted now (409 otherwise). Call under the lock."""
    project = ctx.flow(slug)
    machine = project.machine
    if machine.current_checkpoint != "scoping" or machine.status in ("awaiting_review", "approved"):
        raise TransitionError(
            f"cannot {what}: the project is at {machine.current_checkpoint} "
            f"({machine.status}){hint}"
        )
    return project


# ---- protocol ------------------------------------------------------------------------------------


def edit_protocol(ctx: ApiContext, slug: str, body: ProtocolEdit) -> dict[str, Any]:
    """``PUT …/scoping/protocol``: write the scoping protocol, or replace its draft, with the
    person's (like ``edit``)."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        version = project.edit_protocol(body.text, by=body.by)
    return {"edited": "scoping", "protocol_version": version, "status": project.machine.status}


def amend(ctx: ApiContext, slug: str, body: ProtocolAmend) -> dict[str, Any]:
    """``POST /protocol/amendments``: amend the adopted protocol after scoping is approved (like
    ``literate amend``)."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        amendment = amend_protocol(
            project, body.text, body.reason, by=body.by, base_version=body.base_version
        )
    return {
        **amendment.model_dump(mode="json"),
        "checkpoint": project.machine.current_checkpoint,
        "status": project.machine.status,
    }


def protocol_versions(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /protocol/versions``: every protocol version, oldest first, with how it came about
    and what each stage recorded under it (H13-7); ``in_force`` is the adopted version (0: none)."""
    store = ctx.store(slug)
    return {
        "in_force": store.meta.protocol_version,
        "versions": [v.model_dump(mode="json") for v in protocol_history(store)],
    }


def protocol_version(ctx: ApiContext, slug: str, version: int) -> dict[str, Any]:
    """``GET /protocol/versions/{version}``: one version's text, and the structured protocol when
    the text can be read as one (``protocol`` is ``None`` otherwise)."""
    store = ctx.store(slug)
    try:
        text = store.read_version("protocol", version)
    except UnknownRecordError as exc:
        raise RecordNotFoundError(f"the project has no protocol v{version}") from exc
    try:
        parsed: dict[str, Any] | None = protocol_from_yaml(text).model_dump(mode="json")
    except ProtocolError:
        parsed = None
    return {"version": version, "text": text, "protocol": parsed}


def list_amendments(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /protocol/amendments``: every amendment of the protocol, oldest first."""
    return {"amendments": [a.model_dump(mode="json") for a in amendments(ctx.store(slug))]}


# ---- scoping -------------------------------------------------------------------------------------


def run_scoping_job(ctx: ApiContext, slug: str, body: RunScoping) -> dict[str, Any]:
    """``POST …/scoping/run`` (202): start the scoping agent as a background job.

    Every check runs under the project's write lock, before anything is written; the project is
    then marked busy until the job ends, so no other write can interleave with the run.
    """
    with ctx.writing(slug):
        project = _require_draftable(ctx, slug, "run scoping")
        load_question_lists(project, body.question_files)  # 422 before anything is written
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="scoping"
        )  # 422 before the job
        args = jobs.choice(
            body.runtime, body.model, question_files=body.question_files, request=body.request
        )
        return start_job(ctx, project.store, "run scoping", jobs.SCOPING_RUN, args, stage="scoping")


def talk(ctx: ApiContext, slug: str, body: TalkIn) -> dict[str, Any]:
    """``POST …/scoping/talk``: one interview turn before the draft: the reply, the summary so
    far, and ``ready``."""
    if not body.text.strip():
        raise InputError("a message must not be blank")
    refuse_nul(body.text, "a message")
    with ctx.writing(slug):  # the turn writes the chat, events and costs
        project = ctx.flow(slug)
        tracker, runtime, model = ctx.runtime_for(
            project.store, body.runtime, body.model, task="chat"
        )
        try:
            reply = scoping_interview(
                project, runtime, tracker, body.text, edit=body.edit, by=body.by, model=model
            )
        except EditError as exc:
            raise InputError(str(exc)) from exc
    return reply.model_dump(mode="json")


def open_chat(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``POST …/scoping/open``: post the interview's opening messages if the scoping chat has not
    started (no model call). ``opened`` says whether they were posted now; calling again changes
    nothing."""
    with ctx.writing(slug):
        posted = open_interview(ctx.flow(slug))
    return {"opened": posted is not None, "messages": list(posted or ())}


def confirm(ctx: ApiContext, slug: str, body: HumanAction) -> dict[str, Any]:
    """``POST …/scoping/confirm``: the person agrees with the agent's restatement of their answer,
    so the held question is posted (no model call). ``question`` is ``None`` when none was held;
    nothing changes then."""
    with ctx.writing(slug):
        question = confirm_answer(ctx.flow(slug), by=body.by)
    return {"question": question}


def understanding(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET …/scoping/understanding``: what the scoping agent has understood in the interview,
    whether it can draft, whether a question waits for the person's yes, and how many questions
    it has asked of how many it may ask now."""
    store = ctx.store(slug)
    return {
        "understanding": [i.model_dump() for i in latest_understanding(store)],
        "ready": interview_ready(store),
        # the agent restated the last answer and holds its next question for the person's yes
        "pending": pending_question(store) is not None,
        "questions_asked": questions_asked(store),
        "question_limit": question_limit(store),
    }


def edit_summary(ctx: ApiContext, slug: str, body: UnderstandingEdit) -> dict[str, Any]:
    """``PUT …/scoping/understanding``: the person changes, adds or (with an empty value) removes
    one line of the interview's summary; the agent keeps it as they wrote it. Returns the new
    summary."""
    refuse_nul(body.label + body.value, "a line of the summary")
    with ctx.writing(slug):
        try:
            items = edit_understanding(ctx.flow(slug), body.label, body.value, by=body.by)
        except (DecisionError, TransitionError):
            raise
        except ValueError as exc:
            raise InputError(str(exc)) from exc
    return {"understanding": [i.model_dump() for i in items]}


def revise_job(ctx: ApiContext, slug: str, body: ReviseIn) -> dict[str, Any]:
    """``POST …/scoping/revise`` (202): the draft awaiting review is sent back with the person's
    message as the note (now), then drafted again (the job)."""
    if not body.text.strip():
        raise InputError("say what should change")
    refuse_nul(body.text, "a message")
    with ctx.writing(slug):
        project = ctx.flow(slug)
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="scoping"
        )  # 422 before anything is written
        start_revision(project, body.text, body.by)
        args = jobs.choice(body.runtime, body.model, request=body.text)
        return start_job(
            ctx, project.store, "revise scoping", jobs.SCOPING_RUN, args, stage="scoping"
        )


def explore_job(ctx: ApiContext, slug: str, body: ExploreIn) -> dict[str, Any]:
    """``POST …/scoping/explore`` (202): propose directions, each with a search query, as a
    background job; the stage does not move."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        machine = project.machine
        if machine.current_checkpoint != "scoping":
            raise TransitionError(
                f"directions are explored at scoping; the project is at "
                f"{machine.current_checkpoint} ({machine.status})"
            )
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="scoping"
        )  # 422 before the job
        args = jobs.choice(body.runtime, body.model, request=body.request)
        return start_job(
            ctx, project.store, "explore scoping", jobs.SCOPING_EXPLORE, args, stage="scoping"
        )


def directions(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET …/scoping/directions``: the latest directions (``version`` is ``null`` when none
    were explored yet)."""
    latest = ctx.store(slug).read_latest("directions")
    if latest is None:
        return {"version": None, "directions": []}
    try:
        parsed = directions_from_yaml(latest[1])
    except DirectionsError as exc:
        raise InputError(str(exc)) from exc
    return {"version": latest[0], **parsed.model_dump(mode="json")}


def draft_direction(
    ctx: ApiContext, slug: str, direction: str, body: RunAgentChoice
) -> dict[str, Any]:
    """``POST …/directions/{direction}/draft`` (202): draft the protocol for one of the latest
    directions, as a scoping run with it as the request."""
    with ctx.writing(slug):
        project = _require_draftable(ctx, slug, "draft scoping", "; send the draft back first")
        latest = project.store.read_latest("directions")
        try:
            found = directions_from_yaml(latest[1]).directions if latest is not None else []
        except DirectionsError as exc:
            raise InputError(str(exc)) from exc
        chosen = next((d for d in found if d.id == direction), None)
        if chosen is None:
            raise RecordNotFoundError(f"no direction {direction!r} in the latest directions")
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="scoping"
        )  # 422 before the job
        args = jobs.choice(body.runtime, body.model, request=draft_request(chosen))
        return start_job(ctx, project.store, "run scoping", jobs.SCOPING_RUN, args, stage="scoping")


def criteria_trial_job(ctx: ApiContext, slug: str, body: TryCriteria) -> dict[str, Any]:
    """``POST …/scoping/criteria-trial`` (202): try the draft's criteria on the library's papers
    as a background job (H7-2a). Refused before anything is written: 422 for an empty library,
    409 unless a scoping draft with criteria awaits review."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        if not project.store.list_papers():
            raise InputError("the library is empty: upload your papers to try the criteria")
        check_trial(project)
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="scoping"
        )  # 422 before the job
        args = jobs.choice(body.runtime, body.model)
        return start_job(
            ctx, project.store, "try the criteria", jobs.CRITERIA_TRIAL, args, stage="scoping"
        )


def criteria_trial(ctx: ApiContext, slug: str) -> dict[str, Any] | None:
    """``GET …/scoping/criteria-trial``: the latest criteria trial and whether it tried the latest
    draft; ``None`` if there is none."""
    view = latest_criteria_trial(ctx.store(slug))
    return None if view is None else view.model_dump(mode="json")


def accept_suggestion_route(
    ctx: ApiContext, slug: str, suggestion: str, body: HumanAction
) -> dict[str, Any]:
    """``POST …/suggestions/{suggestion}/accept``: move one suggestion into the draft awaiting
    review, as the person's new version."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        version = accept_suggestion(project, suggestion, by=body.by)
    return {"protocol_version": version, "status": project.machine.status}


# ---- attachments ---------------------------------------------------------------------------------


def attachments(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /attachments``: the person's own documents for scoping, with the size of their
    text."""
    return {"attachments": [a.model_dump() for a in list_attachments(ctx.store(slug))]}


def attachment_too_big(name: str) -> InputError:
    """The error for an attachment over :data:`MAX_ATTACHMENT_BYTES`."""
    return InputError(f"{name} is larger than {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB")


def check_declared_size(name: str, content_length: str | None) -> None:
    """Refuse an attachment whose declared ``Content-Length`` is over the cap, before anything is
    read."""
    declared = content_length or ""
    if declared.isdigit() and int(declared) > MAX_ATTACHMENT_BYTES:
        raise attachment_too_big(name)


def add_capped(name: str, chunk: bytes, buffer: bytearray) -> None:
    """Add one chunk of an attachment's body to ``buffer``, refusing it once the cap is passed."""
    buffer += chunk
    if len(buffer) > MAX_ATTACHMENT_BYTES:
        raise attachment_too_big(name)


def collect_capped(name: str, chunks: Iterable[bytes], buffer: bytearray | None = None) -> bytes:
    """Read an attachment's body from ``chunks``, stopping once the cap is passed (a 422)."""
    buffer = buffer if buffer is not None else bytearray()
    for chunk in chunks:
        buffer += chunk
        if len(buffer) > MAX_ATTACHMENT_BYTES:
            raise attachment_too_big(name)
    return bytes(buffer)


def attach(ctx: ApiContext, slug: str, name: str, data: bytes, by: str) -> dict[str, Any]:
    """``PUT /attachments/{name}``: attach one document (PDF, .docx, .txt or .md), its body
    already read; its text is extracted now, and a file without text is refused. Never added to
    the library."""
    with ctx.writing(slug):
        return add_attachment(ctx.store(slug), name, data, by=by).model_dump()


def detach(ctx: ApiContext, slug: str, name: str, by: str) -> dict[str, Any]:
    """``DELETE /attachments/{name}``: remove an attachment; the agents no longer see it."""
    with ctx.writing(slug):
        store = ctx.store(slug)
        try:
            removed = remove_attachment(store, name, by=by)
        except UnknownRecordError as exc:
            raise RecordNotFoundError(str(exc)) from exc
    return {"removed": removed}


# ---- chat ----------------------------------------------------------------------------------------


def chat(ctx: ApiContext, slug: str, body: ChatIn) -> dict[str, Any]:
    """``POST /chat``: one chat turn: the reply and any proposed command (a failed turn is
    ``ok: false``). A ``paper`` not in the library, or a calibration paper nobody has
    answered yet, is refused before anything is written or paid for."""
    if not body.text.strip() or len(body.text) > MAX_MESSAGE:  # before a runtime is built
        raise InputError(f"a chat message must be 1 to {MAX_MESSAGE} characters, not blank")
    refuse_nul(body.text, "a message")
    with ctx.writing(slug):  # the turn writes the chat, events and costs
        project = ctx.flow(slug)
        if body.paper is not None and not project.store.has_paper(body.paper):
            raise RecordNotFoundError(f"no paper {body.paper!r} in {slug}")
        if body.paper is not None:  # before a runtime is built
            refuse_blind(body.paper, blind_papers(project.store))
        tracker, runtime, model = ctx.runtime_for(
            project.store, body.runtime, body.model, task="chat"
        )
        reply = chat_turn(project, runtime, tracker, body.text, paper=body.paper, model=model)
    return {
        "ok": reply.ok,
        "reply": reply.reply,
        "proposed": reply.action.model_dump() if reply.action is not None else None,
        "stop_reason": reply.stop_reason,
        "reason": reply.reason,
        "cost_usd": reply.cost_usd,
    }


def chat_history(ctx: ApiContext, slug: str, limit: int = CHAT_HISTORY_DEFAULT) -> dict[str, Any]:
    """``GET /chat``: the most recent ``limit`` chat messages, oldest first; an answer the person
    changed shows its new wording, with ``edited_from`` its first."""
    messages = chat_view(ctx.store(slug))[-limit:]
    return {"messages": [m.model_dump(mode="json") for m in messages]}
