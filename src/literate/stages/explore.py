"""Scoping, explore first (H1-6): directions a review could take, each with a search query.

For a person who does not yet know what they want. The scoping agent reads the brief, the
person's request, the scoping conversation so far with the interview's latest summary (H9-1d),
and the uploads, and proposes 2 to 4 directions, each with a short search query the person could
start from. The result is a ``directions`` version and a chat message. Exploring is advice only:
it never drafts, submits or approves; choosing a direction starts an ordinary scoping draft with it
(:func:`~literate.core.directions.draft_request`).

Until #974 code also ran each direction's query once on a database as a pilot (a rough paper count
and example papers). The connectors were taken out at the owner's request (2026-12-28): no query is
run, and a new direction has no pilot. A direction stored with one still loads and shows it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.attachments import attachments_text
from literate.core.directions import (
    DIRECTIONS_OUTPUT_SCHEMA,
    DirectionsError,
    directions_from_output,
    directions_to_yaml,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage, Event
from literate.runtime.base import AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.stages.interview import conversation_text

CHECKPOINT = "scoping"
AGENT_ID = "scoping-agent"
EXPLORED = "scoping.explored"

EXPLORE_PROMPT = """You are the scoping agent of LITERATE, a literature review assistant.

The person is not yet sure what their review should be. Before any protocol is drafted, offer
directions it could take: 2 to 4 distinct ones (different angles, populations, outcomes or
widths, not rewordings of one idea). For each give:
- title: a few words.
- review_question: the one question a review in this direction answers.
- finds: what it would find out, in a sentence or two.
- helps: who it would be useful for, and why.
- scope: "narrow", "medium" or "broad".
- query: a short keyword search query the person could start searching a bibliographic
  database with. Use plain words and quoted phrases; AND and OR are allowed.
Ground them in the project brief, the person's request, the conversation so far and the
uploads. Add notes only if something should be said about all of them. Submit with
submit_output."""


class ExploreOutcome(BaseModel):
    """What one explore run did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    stop_reason: str
    directions_version: int | None = None
    reason: str | None = None
    cost_usd: float = 0.0


def explore_scoping(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    request: str = "",
    model: str | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> ExploreOutcome:
    """Propose directions, each with a search query, and write them as a ``directions`` version.

    Advice only: the stage machine is not touched, so a failure is reported in the outcome and as
    an event, and the checkpoint stays as it was.

    Raises:
        TransitionError: the project is not at ``scoping``. Nothing is written.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"directions are explored at scoping; the project is at {machine.current_checkpoint!r}"
        )
    store = flow.store
    asked = request.strip()
    # read before the request joins the chat, so the agent reads that message once
    talked = conversation_text(store)
    if asked:
        store.append("chat", ChatMessage(role="user", text=asked, stage=CHECKPOINT))
    first = "Offer directions this review could take."
    if asked:
        first += f"\n\nThe person says:\n{asked}"
    if talked:
        first += f"\n\n{talked}"
    attached = attachments_text(store)
    if attached:
        first += f"\n\nThe person's own documents:\n\n{attached}"
    uploads = store.list_files()
    if uploads:
        first += "\n\nUploads (read them with the read tools if useful): " + ", ".join(uploads)
    task, tools = build_task(
        store,
        CHECKPOINT,
        EXPLORE_PROMPT,
        tracker,
        messages=[Message(role="user", content=first)],
        output_schema=DIRECTIONS_OUTPUT_SCHEMA,
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)
    if not result.ok:
        return _failed(
            flow, result.stop_reason, f"{result.stop_reason}: {result.error}", result.cost_usd
        )
    try:
        directions = directions_from_output(result.output, asked)
    except DirectionsError as exc:
        return _failed(flow, "invalid_output", f"invalid_output: {exc}", result.cost_usd)
    version = store.write_version("directions", directions_to_yaml(directions))
    store.append(
        "events",
        Event(kind=EXPLORED, stage=CHECKPOINT, by=AGENT_ID, data={"version": version}),
    )
    titles = "; ".join(f"{d.id} {d.title}" for d in directions.directions)
    store.append(
        "chat",
        ChatMessage(
            role="agent",
            text=f"Here are {len(directions.directions)} directions the review could take: "
            f"{titles}. Pick one to draft its protocol, or tell me how to change them.",
            stage=CHECKPOINT,
        ),
    )
    return ExploreOutcome(
        ok=True,
        stop_reason=result.stop_reason,
        directions_version=version,
        cost_usd=result.cost_usd,
    )


def _failed(flow: ProjectFlow, stop_reason: str, reason: str, cost: float) -> ExploreOutcome:
    flow.store.append(
        "events",
        Event(kind=EXPLORED, stage=CHECKPOINT, by=AGENT_ID, data={"failed": reason}),
    )
    return ExploreOutcome(ok=False, stop_reason=stop_reason, reason=reason, cost_usd=cost)
