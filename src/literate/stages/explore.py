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
from typing import Any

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

NO_TRUNCATION = ("openalex", "semantic_scholar", "crossref")
"""The databases whose queries may not hold a ``*`` (#678): OpenAlex's ``search=`` refuses a
wildcard; Semantic Scholar's relevance search and Crossref's ``query=`` read free text, where
``predict*`` is a literal token. (From ``stages/search.py``, taken out in #973.)"""
PLAIN_WORDS = ("semantic_scholar", "crossref")
"""The databases whose search reads no operators (#704): Semantic Scholar's relevance search
("No special query syntax is supported", its API reference) and Crossref's ``query=``, which has
no boolean operators and ranks by how many of the words match (Crossref's support forum)."""
OPERATORS = r"\b(?:AND|OR|NOT)\b|[()]"
"""An operator or bracket, which a :data:`PLAIN_WORDS` database reads as words to match."""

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
- query: a short keyword search query for {database}, which will be run once to show how
  much has been published. {query_words}
Ground them in the project brief, the person's request, the conversation so far and the
uploads. Add notes only if something should be said about all of them. Submit with
submit_output."""


def _query_words(database: str | None) -> str:
    """How the pilot query is written for ``database`` (#756): plain words where it reads no
    operators (:data:`PLAIN_WORDS`), else words, phrases, AND and OR."""
    if database in PLAIN_WORDS:
        words = (
            "Write plain words only, the few that best name the topic: no AND, OR, NOT, brackets "
            "or *, which this database would read as words to match."
        )
        if database == "semantic_scholar":  # as the query agent was told (#678)
            words += " Write a hyphenated word with a space (fault proneness)."
        return words
    words = "Use plain words and quoted phrases; AND and OR are allowed"
    return words + (", but no *." if database in NO_TRUNCATION else ".")


def explore_prompt(database: str | None) -> str:
    """:data:`EXPLORE_PROMPT` for pilots on ``database`` (``None`` when no database can run)."""
    return EXPLORE_PROMPT.format(
        database=database or "a bibliographic database",
        query_words=_query_words(database),
    )


def _query_rules(database: str | None) -> dict[str, Any] | None:
    """The output rules for the pilot queries on ``database`` (#756): no operator or bracket where
    it reads plain words, and no ``*`` where it takes none, as the search plan's rules."""
    refused: list[dict[str, Any]] = []
    if database in PLAIN_WORDS:
        refused.append(
            {
                "not": {
                    "pattern": OPERATORS,
                    "$comment": f"the query holds AND, OR, NOT or a bracket, which {database} "
                    "reads as words to match: give plain words",
                }
            }
        )
    if database in NO_TRUNCATION:
        refused.append(
            {
                "not": {
                    "pattern": r"\*",
                    "$comment": f"the query holds a *, which {database} does not take: write the "
                    "word forms in full",
                }
            }
        )
    if not refused:
        return None
    query = {"allOf": refused}
    return {"properties": {"directions": {"items": {"properties": {"query": query}}}}}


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
    # the pilot database is chosen first, so the agent writes its queries for that database
    connector, unavailable = _pilot_connector(connectors)
    try:
        database = connector.name if connector is not None else None
        task, tools = build_task(
            store,
            CHECKPOINT,
            explore_prompt(database),
            tracker,
            messages=[Message(role="user", content=first)],
            output_schema=DIRECTIONS_OUTPUT_SCHEMA,
            output_rules=_query_rules(database),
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
        directions = _with_pilots_on(drafted, connector, unavailable)
    finally:
        if connector is not None:
            connector.close()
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


def _pilot_connector(provider: ConnectorProvider) -> tuple[Connector | None, str]:
    """The first database of :data:`PILOT_ORDER` that can run, or ``None`` and why none can
    (searching switched off, or every database unavailable)."""
    if not searching_enabled():
        return None, SEARCH_OFF
    skipped: list[str] = []
    for name in PILOT_ORDER:
        try:
            return provider(name), ""
        except ConnectorUnavailableError as exc:
            skipped.append(f"{name}: {exc}")
        except Exception as exc:  # a broken factory: try the next database, and say so
            _log.exception("building the %s connector failed", name)
            skipped.append(f"{name}: unexpected {type(exc).__name__}")
    return None, "no database can run for this review (" + "; ".join(skipped[:3]) + ")"


def _with_pilots_on(
    directions: Directions, connector: Connector | None, unavailable: str
) -> Directions:
    """``directions`` with one pilot search per direction on ``connector``, the first database
    that can run; with none, or while searching is switched off (H2-16b), every pilot carries the
    one reason ``unavailable``."""
    if connector is None:
        return _replace(directions, lambda d: Pilot(reason=unavailable))
    return _replace(directions, lambda d: _pilot(connector, d))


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
