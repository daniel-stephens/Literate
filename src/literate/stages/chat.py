"""The project chat: answers the person and proposes stage actions (SPEC §3.9 ``chat``, §3.2).

One :func:`chat_turn` is one message from the person and one agent reply. The chat agent reads the
brief (in its system prompt), the recent chat and, through the read tools only, the protocol and the
papers. When the message asks for a stage action, the agent *proposes* it: re-run a checkpoint's
agent with a request, or send a draft back with a note. The proposal is recorded as a
``chat.action_proposed`` event and returned with the command that carries it out; the chat never
moves a stage itself, so only the person's own ``run``/``send-back``/``approve`` does (rule 1).
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Collection
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from literate.core.answers import AnswerError, blind_papers
from literate.core.attachments import attachments_text
from literate.core.flow import ProjectFlow
from literate.core.models import ChatMessage, Event, PaperRecord
from literate.runtime.base import SYSTEM_PREFIX, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent

CONTEXT = "chat"
"""The agent context: its tool allowlist key and the ``stage`` on its events."""
AGENT_ID = "chat-agent"
ACTION_PROPOSED = "chat.action_proposed"
HISTORY = 20
"""How many earlier chat messages the agent sees."""
MAX_REPLY = 4000
"""Longest reply the agent may give, in characters."""
MAX_MESSAGE = 4000
"""Longest message a person may send, in characters."""
MAX_ACTION_TEXT = 1000
"""Longest request or note in a proposed action, in characters."""

RUNNABLE: frozenset[str] = frozenset({"scoping"})
"""Checkpoints whose agent ``literate run`` can start today; later stages add theirs."""
NOT_RUNNABLE_STATUSES = ("awaiting_review", "approved")
"""Statuses in which ``literate run`` refuses to draft the checkpoint again."""

_REPLY: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": MAX_REPLY,
    "pattern": r"\S",
}


def allowed_actions(checkpoint: str, status: str) -> list[str]:
    """The actions the chat may propose now: they must be ones the person's command would accept.

    ``run`` only for the current checkpoint, when it has an agent and is not awaiting review or
    approved; ``send_back`` only while the current checkpoint awaits review. At the project
    settings, which awaits review before scoping, only ``start_scoping``: sending the settings
    back does nothing useful (#1084). Never approve on the person's behalf: each action is done
    by the person's own click or command.
    """
    if checkpoint == "project" and status == "awaiting_review":
        return ["start_scoping"]
    actions = []
    if checkpoint in RUNNABLE and status not in NOT_RUNNABLE_STATUSES:
        actions.append("run")
    if status == "awaiting_review":
        actions.append("send_back")
    return actions


def chat_output_schema(checkpoint: str, status: str) -> dict[str, Any]:
    """The chat agent's output for this state: a reply, and an action only where one is valid.

    The action's checkpoint is always the current one, so a schema-valid proposal is a command the
    stage machine and the CLI accept as things stand.
    """
    shapes: list[dict[str, Any]] = [{"type": "null"}]
    allowed = allowed_actions(checkpoint, status)
    if "run" in allowed:
        shapes.append(
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["run"]},
                    "checkpoint": {"type": "string", "enum": [checkpoint]},
                    "request": {"type": "string", "maxLength": MAX_ACTION_TEXT},
                },
                "required": ["kind", "checkpoint"],
                "additionalProperties": False,
            }
        )
    if "start_scoping" in allowed:
        shapes.append(
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["start_scoping"]},
                    "checkpoint": {"type": "string", "enum": [checkpoint]},
                    "brief": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_ACTION_TEXT,
                        "pattern": r"\S",
                    },
                },
                "required": ["kind", "checkpoint", "brief"],
                "additionalProperties": False,
            }
        )
    if "send_back" in allowed:
        shapes.append(
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["send_back"]},
                    "checkpoint": {"type": "string", "enum": [checkpoint]},
                    "note": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_ACTION_TEXT,
                        "pattern": r"\S",
                    },
                },
                "required": ["kind", "checkpoint", "note"],
                "additionalProperties": False,
            }
        )
    return {
        "type": "object",
        "properties": {"reply": _REPLY, "action": {"anyOf": shapes}},
        "required": ["reply"],
        "additionalProperties": False,
    }


SYSTEM_PROMPT = """You are the project chat of LITERATE, a literature review assistant.

Answer the person's message briefly and concretely, from the project brief below, the protocol and
the papers (use the read tools when you need them). You cannot change the project.

How papers are gathered: on the Gather page the query agent drafts keywords (concept blocks) and a
Boolean query for each database the person picks, in that database's syntax. The person runs each
query on the database's own site, records under the query how many records it returned, imports the
database's export (Import results) and uploads the PDFs they found; the library then goes on to
screening. When asked about searching, explain this. Never say
that searching or the databases are switched off, disabled or taken out.

If the message asks for a stage action and it is possible now (see "Actions possible now" below),
propose it in "action" and say in your reply that the person can do it with what is shown under
your reply:
- {"kind": "run", "checkpoint": <current>, "request": ...}: draft the current checkpoint, with the
  request passed to its agent ("add a question on cost").
- {"kind": "send_back", "checkpoint": <current>, "note": ...}: return the draft awaiting review to
  its agent with the note; this is how to ask for changes to a draft awaiting review.
- {"kind": "start_scoping", "checkpoint": "project", "brief": ...}: at the project settings, start
  scoping; the brief (what the person wants the review to cover, in their terms) becomes their
  first message to the scoping agent, which then asks what it needs and drafts the protocol.
If the action is not possible now, say why instead. Only the person approves; never propose
approving. Otherwise leave "action" null.
Submit your answer with submit_output."""


class ChatAction(BaseModel):
    """A stage action the chat proposes; the person carries it out with the web chat's button, or
    in the CLI with :attr:`command`."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["run", "send_back", "start_scoping"]
    checkpoint: str
    text: str = ""
    """The request (``run``), the note (``send_back``) or the brief (``start_scoping``)."""
    command: str
    """The ``literate`` command that does it."""


class ChatReply(BaseModel):
    """The outcome of one chat turn."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reply: str | None = None
    action: ChatAction | None = None
    stop_reason: str
    reason: str | None = None
    """Why the turn failed, when it did."""
    cost_usd: float = 0.0


def refuse_blind(paper: str | None, blind: Collection[str]) -> None:
    """AnswerError when ``paper`` is one of ``blind``, the calibration papers nobody has answered
    yet (:func:`~literate.core.answers.blind_papers`)."""
    if paper is not None and paper in blind:
        raise AnswerError(
            f"{paper} is a calibration paper nobody has answered yet: the chat can talk about it "
            "once every question on it has a person's answer"
        )


def _on_screen(paper: PaperRecord) -> str:
    """The system prompt's part about the paper the person is reading: its id and title only. The
    title is quoted, so one written as an instruction stays a title."""
    return (
        "\n# The paper on the person's screen\n"
        f"{paper.id}: {json.dumps(paper.title, ensure_ascii=False)}\n"
        'The person is reading this paper now. "This paper" or "it" means this one; read it with '
        "the tools before you say what it reports. Earlier messages may be about another paper, "
        "and a message may be about the whole review.\n"
    )


def chat_turn(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    text: str,
    *,
    paper: str | None = None,
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> ChatReply:
    """Record the person's message, run the chat agent once and record its reply.

    A failed run (runtime error, invalid output, budget, an exception from the runtime) is recorded
    as a ``system`` chat message with the reason; no stage changes in any case.

    ``paper`` is the id of the paper on the person's screen (the Review workspace, H5-12): the agent
    is told its id and title. It is not given the paper's answers, so a hidden calibration answer
    cannot reach the person through the chat (SPEC §2 rule 5). A calibration paper nobody has
    answered yet is refused, and the tools do not give its text either, so the chat's own reading
    does not reach the person before their answer.

    Raises:
        ValueError: ``text`` is blank or longer than :data:`MAX_MESSAGE`. Nothing is written.
        BriefMissingError: the project has no brief. Nothing is written.
        AnswerError: ``paper`` is a calibration paper nobody has answered yet. Nothing is written.
        UnknownRecordError: ``paper`` is not in the library. Nothing is written.
    """
    if not text.strip() or len(text) > MAX_MESSAGE:
        raise ValueError(f"a chat message must be 1 to {MAX_MESSAGE} characters, not blank")
    store = flow.store
    blind = blind_papers(store)
    refuse_blind(paper, blind)
    reading = _on_screen(store.read_paper(paper)) if paper is not None else ""
    checkpoint, status = flow.machine.current_checkpoint, flow.machine.status
    history = store.read("chat")[-HISTORY:]
    possible = ", ".join(allowed_actions(checkpoint, status)) or "none"
    attached = attachments_text(store)
    documents = f"\n# The person's own documents\n{attached}\n" if attached else ""
    task, tools = build_task(  # before anything is written: no brief means no turn at all
        store,
        CONTEXT,
        SYSTEM_PROMPT
        + f"\n\n# Where the project is\n{checkpoint} ({status})\n"
        + f"\n# Actions possible now\n{possible}\n"
        + reading
        + documents,
        tracker,
        messages=[*(_as_message(m) for m in history), Message(role="user", content=text)],
        output_schema=chat_output_schema(checkpoint, status),
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
        withheld=blind,
    )
    store.append("chat", ChatMessage(role="user", text=text, stage=checkpoint))
    result, usage_known = run_agent(runtime, task, tools, tracker)
    # agent.run is the turn's last write, so a UI that reloads the chat on it sees the reply; it
    # is written even if a chat write fails, because the call has been paid for (AGENTS §4)
    try:
        if not result.ok:
            reason = f"{result.stop_reason}: {result.error}"
            return _fail(flow, checkpoint, result.stop_reason, reason, result.cost_usd)
        reply = str(result.output["reply"])
        store.append("chat", ChatMessage(role="agent", text=reply, stage=checkpoint))
        action = _action(flow, result.output.get("action"))
        if action is not None:
            store.append(
                "events",
                Event(kind=ACTION_PROPOSED, stage=CONTEXT, by=AGENT_ID, data=action.model_dump()),
            )
        return ChatReply(
            ok=True, reply=reply, action=action, stop_reason="completed", cost_usd=result.cost_usd
        )
    finally:
        # If this write fails too, its error replaces the one in flight; both are store failures,
        # and the run must be recorded whenever the store can still take it.
        record_agent_run(store, CONTEXT, AGENT_ID, result, usage_known=usage_known)


def _as_message(message: ChatMessage) -> Message:
    if message.role == "agent":
        return Message(role="assistant", content=message.text)
    prefix = SYSTEM_PREFIX if message.role == "system" else ""
    return Message(role="user", content=prefix + message.text)


def _action(flow: ProjectFlow, raw: dict[str, Any] | None) -> ChatAction | None:
    if raw is None:
        return None
    slug = shlex.quote(flow.store.slug)
    checkpoint = raw["checkpoint"]
    if raw["kind"] == "run":
        text = raw.get("request", "")
        command = f"literate run {slug} {checkpoint}"
        if text.strip():
            command += f" --request={shlex.quote(text)}"  # "=" so a leading "-" is not an option
        return ChatAction(kind="run", checkpoint=checkpoint, text=text, command=command)
    if raw["kind"] == "start_scoping":
        # in the web app the brief is the first interview message; the CLI has no interview, so
        # its command drafts scoping straight from the brief
        brief = raw.get("brief", "")
        command = f"literate approve {slug} project"
        if brief.strip():
            command += f" && literate run {slug} scoping --request={shlex.quote(brief)}"
        return ChatAction(kind="start_scoping", checkpoint=checkpoint, text=brief, command=command)
    note = raw["note"]
    command = f"literate send-back {slug} {checkpoint} --note={shlex.quote(note)}"
    return ChatAction(kind="send_back", checkpoint=checkpoint, text=note, command=command)


def _fail(
    flow: ProjectFlow, checkpoint: str, stop_reason: str, reason: str, cost: float
) -> ChatReply:
    flow.store.append(
        "chat",
        ChatMessage(
            role="system", text=f"The chat agent could not answer: {reason}", stage=checkpoint
        ),
    )
    return ChatReply(ok=False, stop_reason=stop_reason, reason=reason, cost_usd=cost)
