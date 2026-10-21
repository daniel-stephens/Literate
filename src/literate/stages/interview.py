"""Scoping as a conversation: the agent interviews the person before it drafts (SPEC §3.8, H1-8).

One :func:`scoping_interview` call is one message from the person and one reply from the scoping
agent in interview mode. The agent asks one or two questions at a time, confirms what it has
understood, and keeps a running summary of it (label/value pairs) that is recorded as a
``scoping.understood`` event. It says when it has enough to draft (``ready``); it never writes a
protocol here and no stage moves. :func:`conversation_text` gives the drafting agent the same
conversation and the latest summary, so the draft is built from all of it.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.attachments import attachments_text
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage, Event
from literate.core.store import ProjectStore
from literate.runtime.base import AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent

CHECKPOINT = "scoping"
AGENT_ID = "scoping-agent"
UNDERSTOOD = "scoping.understood"
"""The event holding the interview's latest summary."""
HISTORY = 30
"""How many scoping chat messages the interview and the drafting agent see."""
MAX_ITEMS = 12
_UNSET = re.compile(
    r"^\s*(not\s+(yet\s+)?(set|specified|given|known|stated)(\s+yet)?|unknown|n/a|tbd|none\s+yet)"
    r"\s*[.!]?\s*$",
    re.I,
)
"""A whole value that only says nothing is known yet; a real answer that starts so is kept."""
MAX_REPLY = 4000

INTERVIEW_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "confirm": {"type": "string", "minLength": 1, "maxLength": MAX_REPLY, "pattern": r"\S"},
        "questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 2,
            "items": {"type": "string", "minLength": 1, "maxLength": 600, "pattern": r"\S"},
        },
        "understanding": {
            "type": "array",
            "maxItems": MAX_ITEMS,
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "minLength": 1, "maxLength": 60},
                    "value": {"type": "string", "minLength": 1, "maxLength": 400},
                },
                "required": ["label", "value"],
                "additionalProperties": False,
            },
        },
        "ready": {"type": "boolean"},
    },
    "required": ["confirm", "questions", "understanding", "ready"],
    "additionalProperties": False,
}

INTERVIEW_PROMPT = """You are the scoping agent of LITERATE, a literature review assistant, in an
interview with the person before any protocol is drafted.

Your job is to understand the review well enough to draft a protocol the person will accept. Go
back and forth: ask one or two short questions at a time, the ones that matter most now, and
confirm what you have understood in your own words before moving on. Cover, as needed: the review
question and why the person is doing the review (what they will use it for); the topic's limits
(years, languages, populations, settings); the kinds of work that count (datasets, benchmarks,
empirical studies, surveys); where to search; what must be extracted from each paper; and what
should be excluded. Do not ask what the person already said or what their documents answer. Never
invent a value the person has not given.

"confirm" is one or two sentences, in your own words, saying what you took from the person's last
message. "questions" holds your next one or two questions, each a single short question; when
"ready" is true, the one question is whether to draft the protocol now. The person sees "confirm",
then the questions; do not paste the summary into either, as the person sees "understanding"
beside the chat.

Keep "understanding" as the full, current summary of what the person has told you so far, as short
label/value pairs ("Review question", "Purpose", "Years", "Sources", "Include", "Exclude", ...);
leave a label out until the person has given it (never "not set" or "unknown"), and revise it as
answers come in. Set "ready" to true only when you know at least the review question, its
purpose, the years, the kinds of work that count and what to extract; then your one question is
whether to draft now. You do not draft here: the person starts the draft. Submit with
submit_output."""


class UnderstoodItem(BaseModel):
    """One line of the interview's summary."""

    model_config = ConfigDict(frozen=True)

    label: str
    value: str


class InterviewReply(BaseModel):
    """What one interview turn did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reply: str | None = None
    understanding: tuple[UnderstoodItem, ...] = ()
    ready: bool = False
    stop_reason: str
    reason: str | None = None
    """Why the turn failed, when it did."""
    cost_usd: float = 0.0


def scoping_interview(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    text: str,
    *,
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> InterviewReply:
    """One interview turn: record the person's ``text``, get the agent's reply and summary.

    Raises:
        TransitionError: the project is not at scoping, or the draft awaits review or is approved
            (talk to it with revise instead). Nothing is written.
        BriefMissingError: the project has no brief. Nothing is written.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"the interview is at scoping; the project is at {machine.current_checkpoint!r}"
        )
    if machine.status in ("awaiting_review", "approved"):
        raise TransitionError(
            f"scoping is {machine.status}: revise the draft instead of starting the interview"
        )
    store = flow.store
    history = _scoping_chat(store)
    documents = attachments_text(store)
    system = INTERVIEW_PROMPT
    if documents:
        system += f"\n\n# The person's own documents\n{documents}"
    summary = latest_understanding(store)
    if summary:
        system += "\n\n# What you have understood so far\n" + _lines(summary)
    task, tools = build_task(  # before anything is written: no brief means no turn at all
        store,
        CHECKPOINT,
        system,
        tracker,
        messages=[*(_as_message(m) for m in history), Message(role="user", content=text)],
        output_schema=INTERVIEW_OUTPUT_SCHEMA,
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    store.append("chat", ChatMessage(role="user", text=text, stage=CHECKPOINT))
    result, usage_known = run_agent(runtime, task, tools, tracker)
    try:
        if not result.ok:
            reason = f"{result.stop_reason}: {result.error}"
            store.append(
                "chat",
                ChatMessage(
                    role="system",
                    text=f"The scoping agent could not answer: {reason}",
                    stage=CHECKPOINT,
                ),
            )
            return InterviewReply(
                ok=False, stop_reason=result.stop_reason, reason=reason, cost_usd=result.cost_usd
            )
        asked = [str(q).strip() for q in result.output["questions"]]
        reply = "\n\n".join([str(result.output["confirm"]).strip(), *asked])
        items = tuple(
            UnderstoodItem(**item)
            for item in result.output["understanding"]
            if not _UNSET.match(item["value"])  # a placeholder is not something understood
        )
        ready = bool(result.output["ready"])
        store.append("chat", ChatMessage(role="agent", text=reply, stage=CHECKPOINT))
        store.append(
            "events",
            Event(
                kind=UNDERSTOOD,
                stage=CHECKPOINT,
                by=AGENT_ID,
                data={"understanding": [i.model_dump() for i in items], "ready": ready},
            ),
        )
        return InterviewReply(
            ok=True,
            reply=reply,
            understanding=items,
            ready=ready,
            stop_reason="completed",
            cost_usd=result.cost_usd,
        )
    finally:
        record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)


def latest_understanding(store: ProjectStore) -> tuple[UnderstoodItem, ...]:
    """The interview's latest summary; empty before the first interview turn."""
    for event in reversed(store.read("events")):
        if event.kind == UNDERSTOOD:
            return tuple(UnderstoodItem(**item) for item in event.data.get("understanding", []))
    return ()


def interview_ready(store: ProjectStore) -> bool:
    """Whether the latest interview turn said it has enough to draft."""
    for event in reversed(store.read("events")):
        if event.kind == UNDERSTOOD:
            return bool(event.data.get("ready", False))
    return False


def conversation_text(store: ProjectStore) -> str | None:
    """The scoping conversation so far and the latest summary, for the drafting agent; ``None``
    when there has been no conversation."""
    history = _scoping_chat(store)
    summary = latest_understanding(store)
    if not history and not summary:
        return None
    parts = []
    if history:
        who = {"user": "Person", "agent": "You", "system": "System"}
        parts.append(
            "The conversation so far (oldest first):\n"
            + "\n".join(f"{who[m.role]}: {m.text}" for m in history)
        )
    if summary:
        parts.append("What you understood in the interview:\n" + _lines(summary))
    return "\n\n".join(parts)


def _scoping_chat(store: ProjectStore) -> list[ChatMessage]:
    return [m for m in store.read("chat") if m.stage == CHECKPOINT][-HISTORY:]


def _lines(items: tuple[UnderstoodItem, ...]) -> str:
    return "\n".join(f"- {item.label}: {item.value}" for item in items)


def _as_message(message: ChatMessage) -> Message:
    if message.role == "agent":
        return Message(role="assistant", content=message.text)
    prefix = "[system] " if message.role == "system" else ""
    return Message(role="user", content=prefix + message.text)
