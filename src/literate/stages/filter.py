"""The filter agent: screens one library paper against the adopted protocol (SPEC §3.8 filter).

One :func:`screen_paper` call is one agent run at the ``filter`` checkpoint. The agent sees the
protocol's review question and criteria and the paper's title, year, venue and abstract (or, with no
abstract, the start of its text), and submits a verdict and a reason for every criterion
(:data:`~literate.core.screening.SCREENING_OUTPUT_SCHEMA`). Code checks the checklist, derives the
decision (:func:`~literate.core.screening.decide`) and appends it to ``decisions.jsonl`` as a draft
by :data:`AGENT_ID`. A failure appends no decision and records ``screening.failed``; it does not
fail the checkpoint (the whole-library run decides that, H3-1b). Nothing the agent records is final:
a person confirms or overturns it (H3-2, H3-3).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import Decision, DecisionValue, Event, PaperRecord
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.screening import (
    SCREENING_OUTPUT_SCHEMA,
    ScreeningError,
    checklist_from_output,
    criterion_ids,
)
from literate.core.store import ProjectStore, UnknownRecordError
from literate.runtime.base import AgentResult, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.tools.registry import shorten

CHECKPOINT = "filter"
AGENT_ID = "filter-agent"
"""The ``by`` on the filter agent's decisions, tool calls and events."""
SCREENING_FAILED = "screening.failed"
"""The event a screening that recorded no decision leaves, with the paper and the reason."""
MAX_TEXT_CHARS = 4_000
"""Characters of a paper's first pages shown when it has no abstract."""

SYSTEM_PROMPT = """You are the filter agent of LITERATE, a literature review assistant.

You screen one paper at a time against the review's inclusion and exclusion criteria. You
propose; the person decides. You cannot approve anything.

Judge every criterion listed below, each exactly once, by its id:
- "met": the paper clearly satisfies it (for an exclusion criterion: the exclusion applies);
- "not_met": the paper clearly does not;
- "unclear": the title and abstract do not say.
Give each verdict a one-sentence reason grounded in the paper. Do not guess: prefer "unclear" to a
verdict the text does not support. Then give a one-sentence overall reason and your confidence
(0 to 1) that the checklist is right. The decision itself is derived from your verdicts. You may
read the paper's pages with read_paper_pages or search_paper_text if the abstract is not enough.
Submit with submit_output."""


class ScreeningOutcome(BaseModel):
    """What one screening did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    """``True`` when a decision was recorded."""
    paper_id: str
    stop_reason: str
    decision: DecisionValue | None = None
    criterion: str | None = None
    reason: str | None = None
    """The overall reason of a recorded decision, or why the screening failed."""
    cost_usd: float = 0.0


def screen_paper(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    paper_id: str,
    *,
    model: str | None = None,
    max_turns: int = 4,
    seed: int | None = None,
) -> ScreeningOutcome:
    """Have the agent judge ``paper_id`` against the adopted protocol and record the decision.

    Raises:
        TransitionError: ``filter`` is not the current checkpoint or not drafting, the project has
            no adopted protocol, or the protocol has no criteria. Nothing is written.
        UnknownRecordError: no such paper in the library. Nothing is written.
    """
    store = flow.store
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status != "drafting":
        raise TransitionError(
            f"screening needs {CHECKPOINT!r} drafting; the project is at "
            f"{machine.current_checkpoint!r} ({machine.status})"
        )
    version = store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    protocol = protocol_from_yaml(store.read_version("protocol", version))
    if not criterion_ids(protocol):
        raise TransitionError(f"protocol v{version} has no inclusion or exclusion criteria")
    paper = store.read_paper(paper_id)  # UnknownRecordError for an unknown id
    task, tools = build_task(
        store,
        CHECKPOINT,
        SYSTEM_PROMPT,
        tracker,
        messages=[Message(role="user", content=paper_message(store, protocol, paper))],
        output_schema=SCREENING_OUTPUT_SCHEMA,
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)
    if not result.ok:
        return _failed(
            store, paper_id, result.stop_reason, f"{result.stop_reason}: {result.error}", result
        )
    try:
        screening = checklist_from_output(result.output, protocol)
    except ScreeningError as exc:
        return _failed(store, paper_id, "invalid_output", f"invalid_output: {exc}", result)
    store.append(
        "decisions",
        Decision(
            paper_id=paper_id,
            stage=CHECKPOINT,
            decision=screening.decision,
            criterion=screening.criterion,
            reason=screening.reason,
            confidence=screening.confidence,
            by=AGENT_ID,
            protocol_version=version,
            checks=list(screening.checks),
        ),
    )
    return ScreeningOutcome(
        ok=True,
        paper_id=paper_id,
        stop_reason=result.stop_reason,
        decision=screening.decision,
        criterion=screening.criterion,
        reason=screening.reason,
        cost_usd=result.cost_usd,
    )


def paper_message(store: ProjectStore, protocol: Protocol, paper: PaperRecord) -> str:
    """The agent's first message: the question, the criteria and what is known of the paper."""
    criteria = "\n".join(
        [f"- {c.id} (include if met): {c.text}" for c in protocol.inclusion]
        + [f"- {c.id} (exclude if met): {c.text}" for c in protocol.exclusion]
    )
    lines = [f"Paper id: {paper.id}", f"Title: {paper.title}"]
    if paper.year:
        lines.append(f"Year: {paper.year}")
    if paper.venue:
        lines.append(f"Venue: {paper.venue}")
    if paper.abstract and paper.abstract.strip():
        lines.append(f"Abstract: {' '.join(paper.abstract.split())}")
    else:
        text = _first_text(store, paper.id)
        lines.append(
            f"No abstract. The start of the paper's text:\n{text}"
            if text
            else "No abstract or text."
        )
    return f"Review question: {protocol.review_question}\n\nCriteria:\n{criteria}\n\n" + "\n".join(
        lines
    )


def _first_text(store: ProjectStore, paper_id: str) -> str:
    try:
        pages = store.read_pages(paper_id)
    except UnknownRecordError:
        return ""
    text = "\n".join(f"[page {p.page}] {p.text.strip()}" for p in pages if p.text.strip())
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS] + " [… cut]"


def _failed(
    store: ProjectStore, paper_id: str, stop_reason: str, reason: str, result: AgentResult
) -> ScreeningOutcome:
    reason = shorten(reason)
    store.append(
        "events",
        Event(
            kind=SCREENING_FAILED,
            stage=CHECKPOINT,
            by=AGENT_ID,
            data={"paper_id": paper_id, "stop_reason": stop_reason, "reason": reason},
        ),
    )
    return ScreeningOutcome(
        ok=False,
        paper_id=paper_id,
        stop_reason=stop_reason,
        reason=reason,
        cost_usd=result.cost_usd,
    )
