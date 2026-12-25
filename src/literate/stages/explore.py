"""Scoping, explore first (H1-6): directions a review could take, each with a pilot search.

For a person who does not yet know what they want. The scoping agent reads the brief, the
person's request, the scoping conversation so far with the interview's latest summary (H9-1d),
and the uploads, and proposes 2 to 4 directions. Code then searches each
direction's query once on the review's broadest database that can run, so every direction shows a
rough paper count and a few example papers. The result is a ``directions`` version and a chat
message. Exploring is advice only: it never drafts, submits or approves; choosing a direction
starts an ordinary scoping draft with it (:func:`~literate.core.directions.draft_request`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict

from literate.connectors.base import (
    SEARCH_OFF,
    Connector,
    ConnectorError,
    ConnectorUnavailableError,
    searching_enabled,
)
from literate.core.attachments import attachments_text
from literate.core.directions import (
    DIRECTIONS_OUTPUT_SCHEMA,
    MAX_ABSTRACT,
    MAX_EXAMPLES,
    Direction,
    Directions,
    DirectionsError,
    Example,
    Pilot,
    directions_from_output,
    directions_to_yaml,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import ChatMessage, Event, PaperRecord
from literate.core.review_config import review_connectors
from literate.runtime.base import AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.stages.interview import conversation_text

_log = logging.getLogger(__name__)

CHECKPOINT = "scoping"
AGENT_ID = "scoping-agent"
EXPLORED = "scoping.explored"

PILOT_ORDER = (
    "openalex",
    "semantic_scholar",
    "crossref",
    "scopus",
    "pubmed",
    "arxiv",
    "ieee",
    "acm",
)
"""Databases tried for the pilots, broadest first; the first that can run is used for all."""

ConnectorProvider = Callable[[str], Connector]

EXPLORE_PROMPT = """You are the scoping agent of LITERATE, a literature review assistant.

The person is not yet sure what their review should be. Before any protocol is drafted, offer
directions it could take: 2 to 4 distinct ones (different angles, populations, outcomes or
widths, not rewordings of one idea). For each give:
- title: a few words.
- review_question: the one question a review in this direction answers.
- finds: what it would find out, in a sentence or two.
- helps: who it would be useful for, and why.
- scope: "narrow", "medium" or "broad".
- query: a short keyword search query for a bibliographic database (plain words and phrases,
  AND / OR allowed), which will be run once to show how much has been published.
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
    provider: ConnectorProvider | None = None,
    max_turns: int = 6,
    seed: int | None = None,
) -> ExploreOutcome:
    """Propose directions with pilots and write them as a ``directions`` version.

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
    connectors = provider or review_connectors(store)  # a bad config.yaml fails before any call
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
        drafted = directions_from_output(result.output, asked)
    except DirectionsError as exc:
        return _failed(flow, "invalid_output", f"invalid_output: {exc}", result.cost_usd)
    directions = with_pilots(drafted, connectors)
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


def with_pilots(directions: Directions, provider: ConnectorProvider) -> Directions:
    """``directions`` with one pilot search per direction on the first database that can run.

    While searching is switched off (H2-16b) every pilot carries that one reason instead.
    """
    if not searching_enabled():
        return _replace(directions, lambda d: Pilot(reason=SEARCH_OFF))
    connector: Connector | None = None
    skipped: list[str] = []
    for name in PILOT_ORDER:
        try:
            connector = provider(name)
            break
        except ConnectorUnavailableError as exc:
            skipped.append(f"{name}: {exc}")
        except Exception as exc:  # a broken factory: try the next database, and say so
            _log.exception("building the %s connector failed", name)
            skipped.append(f"{name}: unexpected {type(exc).__name__}")
    if connector is None:
        reason = "no database can run for this review (" + "; ".join(skipped[:3]) + ")"
        return _replace(directions, lambda d: Pilot(reason=reason))
    try:
        return _replace(directions, lambda d: _pilot(connector, d))
    finally:
        connector.close()


def _pilot(connector: Connector, direction: Direction) -> Pilot:
    try:
        page = connector.search_page(direction.query, limit=MAX_EXAMPLES)
    except ConnectorError as exc:
        return Pilot(database=connector.name, reason=str(exc)[:300])
    except Exception as exc:  # one direction's pilot must not lose the others
        _log.exception("the pilot search for %s failed", direction.id)
        return Pilot(database=connector.name, reason=f"unexpected {type(exc).__name__}")
    return Pilot(
        database=connector.name,
        total=page.total,
        examples=tuple(_example(record) for record in page.records[:MAX_EXAMPLES]),
    )


def _example(record: PaperRecord) -> Example:
    abstract = record.abstract
    if abstract and len(abstract) > MAX_ABSTRACT:
        abstract = abstract[:MAX_ABSTRACT].rstrip() + "…"
    return Example(
        id=record.id,
        title=record.title,
        year=record.year,
        venue=record.venue,
        doi=record.doi,
        url=record.url,
        abstract=abstract,
    )


def _replace(directions: Directions, pilot: Callable[[Direction], Pilot]) -> Directions:
    return directions.model_copy(
        update={
            "directions": tuple(
                d.model_copy(update={"pilot": pilot(d)}) for d in directions.directions
            )
        }
    )


def _failed(flow: ProjectFlow, stop_reason: str, reason: str, cost: float) -> ExploreOutcome:
    flow.store.append(
        "events",
        Event(kind=EXPLORED, stage=CHECKPOINT, by=AGENT_ID, data={"failed": reason}),
    )
    return ExploreOutcome(ok=False, stop_reason=stop_reason, reason=reason, cost_usd=cost)
