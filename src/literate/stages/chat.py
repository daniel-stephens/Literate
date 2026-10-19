"""The project chat: answers the person and proposes stage actions (SPEC §3.9 ``chat``, §3.2).

One :func:`chat_turn` is one message from the person and one agent reply. The chat agent reads the
brief (in its system prompt), the recent chat and, through the read tools only, the protocol and the
papers. When the message asks for a stage action, the agent *proposes* it: re-run a checkpoint's
agent with a request, or send a draft back with a note. The proposal is recorded as a
``chat.action_proposed`` event and returned with the command that carries it out; the chat never
moves a stage itself, so only the person's own ``run``/``send-back``/``approve`` does (rule 1).
"""

from __future__ import annotations

import shlex
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from literate.core.flow import ProjectFlow
from literate.core.models import ChatMessage, Event
from literate.core.stages import CHECKPOINTS
from literate.runtime.base import AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent

CONTEXT = "chat"
"""The agent context: its tool allowlist key and the ``stage`` on its events."""
AGENT_ID = "chat-agent"
ACTION_PROPOSED = "chat.action_proposed"
HISTORY = 20
"""How many earlier chat messages the agent sees."""
MAX_REPLY = 4000
MAX_MESSAGE = 4000
"""Longest message a person may send, in characters."""

_DRAFTED = [c for c in CHECKPOINTS if c not in ("project", "done")]

CHAT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reply": {"type": "string", "minLength": 1, "maxLength": MAX_REPLY, "pattern": r"\S"},
        "action": {
            "anyOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["run"]},
                        "checkpoint": {"type": "string", "enum": _DRAFTED},
                        "request": {"type": "string", "maxLength": 1000},
                    },
                    "required": ["kind", "checkpoint"],
                    "additionalProperties": False,
                },
                {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["send_back"]},
                        "checkpoint": {"type": "string", "enum": _DRAFTED},
                        "note": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 1000,
                            "pattern": r"\S",
                        },
                    },
                    "required": ["kind", "checkpoint", "note"],
                    "additionalProperties": False,
                },
            ]
        },
    },
    "required": ["reply"],
    "additionalProperties": False,
}
"""The chat agent's output: a reply and at most one proposed action (never approve)."""

SYSTEM_PROMPT = """You are the project chat of LITERATE, a literature review assistant.

Answer the person's message briefly and concretely, from the project brief below, the protocol and
the papers (use the read tools when you need them). You cannot change the project.

If the message asks for a stage action, propose it in "action" and say in your reply that the person
can run the command shown to them:
- {"kind": "run", "checkpoint": ..., "request": ...}: draft the checkpoint again, with the request
  passed to its agent ("add a question on cost").
- {"kind": "send_back", "checkpoint": ..., "note": ...}: return the draft awaiting review to its
  agent with the note.
Only the person approves; never propose approving. Otherwise leave "action" null.
Submit your answer with submit_output."""


class ChatAction(BaseModel):
    """A stage action the chat proposes; the person carries it out with :attr:`command`."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["run", "send_back"]
    checkpoint: str
    text: str = ""
    """The request (``run``) or the note (``send_back``)."""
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


def chat_turn(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    text: str,
    *,
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> ChatReply:
    """Record the person's message, run the chat agent once and record its reply.

    A failed run (runtime error, invalid output, budget, an exception from the runtime) is recorded
    as a ``system`` chat message with the reason; no stage changes in any case.

    Raises:
        ValueError: ``text`` is blank or longer than :data:`MAX_MESSAGE`. Nothing is written.
    """
    if not text.strip() or len(text) > MAX_MESSAGE:
        raise ValueError(f"a chat message must be 1 to {MAX_MESSAGE} characters, not blank")
    store = flow.store
    checkpoint = flow.machine.current_checkpoint
    history = store.read("chat")[-HISTORY:]
    store.append("chat", ChatMessage(role="user", text=text, stage=checkpoint))
    task, tools = build_task(
        store,
        CONTEXT,
        SYSTEM_PROMPT + f"\n\n# Where the project is\n{checkpoint} ({flow.machine.status})\n",
        tracker,
        messages=[*(_as_message(m) for m in history), Message(role="user", content=text)],
        output_schema=CHAT_OUTPUT_SCHEMA,
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(store, CONTEXT, AGENT_ID, result, usage_known=usage_known)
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


def _as_message(message: ChatMessage) -> Message:
    if message.role == "agent":
        return Message(role="assistant", content=message.text)
    prefix = "[system] " if message.role == "system" else ""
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
            command += f" --request {shlex.quote(text)}"
        return ChatAction(kind="run", checkpoint=checkpoint, text=text, command=command)
    note = raw["note"]
    command = f"literate send-back {slug} {checkpoint} --note {shlex.quote(note)}"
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
