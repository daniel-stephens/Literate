"""Try the draft criteria on the person's own papers before scoping is approved (H7-2a).

While ``scoping`` awaits review, :func:`try_criteria` has the filter agent screen up to
``max_papers`` library papers (the ones the person uploaded) against the latest protocol draft. It
is a trial: nothing is written to ``decisions.jsonl`` and the stage machine does not move. Like
screening, a paper whose output fails is tried once more (H7-1); after that it is listed as not
judged. The result is one ``criteria.tried`` event, so the person can see which of their own
papers the criteria would exclude or leave unsure, and why, before they adopt them. Each agent
call is recorded (``agent.run`` and its cost) under ``scoping``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.flow import ProjectFlow
from literate.core.guide import AdoptedGuide
from literate.core.machine import TransitionError
from literate.core.models import DecisionValue, Event
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.screening import (
    SCREENING_OUTPUT_SCHEMA,
    ScreeningError,
    checklist_from_output,
    criterion_ids,
    screening_output_rules,
)
from literate.core.store_api import Store
from literate.runtime.base import AgentResult, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.stages.filter import SYSTEM_PROMPT, paper_message
from literate.tools.read_tools import register_read_tools
from literate.tools.registry import ToolRegistry, shorten

CHECKPOINT = "scoping"
AGENT_ID = "filter-agent"
"""The trial is the filter agent's work, recorded under ``scoping``."""
CRITERIA_TRIED = "criteria.tried"
"""The event a trial leaves: the protocol version and a row per paper."""
MAX_PAPERS = 10
"""Papers a trial screens by default: enough to show a criterion that works against the review."""


class TrialRow(BaseModel):
    """What the agent would decide on one paper, or why it could not judge it."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    title: str
    decision: DecisionValue | None = None
    criterion: str | None = None
    reason: str
    confidence: float | None = None
    """The agent's confidence in its decision; ``None`` when not judged."""
    failure: str | None = None
    """Why the agent gave no verdict (a stop reason or ``invalid_output``); ``None`` if it did."""
    checks: list[dict[str, Any]] = []


class CriteriaTrial(BaseModel):
    """A trial of the draft criteria: the protocol version it tried and a row per paper."""

    model_config = ConfigDict(frozen=True)

    protocol_version: int
    rows: tuple[TrialRow, ...]
    stopped: str | None = None
    """Why the trial ended before every chosen paper (``budget``), else ``None``."""
    cost_usd: float = 0.0


class TrialView(BaseModel):
    """The latest trial and whether it tried the latest draft (a newer draft makes it stale)."""

    model_config = ConfigDict(frozen=True)

    trial: CriteriaTrial
    current: bool


def try_criteria(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    model: str | None = None,
    max_papers: int = MAX_PAPERS,
    seed: int | None = None,
) -> CriteriaTrial:
    """Screen up to ``max_papers`` library papers against the latest protocol draft, as a trial.

    Raises:
        TransitionError: ``scoping`` is not awaiting review, there is no draft, the draft has no
            inclusion or exclusion criteria, or the library is empty. Nothing is written.
        ValueError: ``max_papers`` is below 1.
    """
    if max_papers < 1:
        raise ValueError(f"max_papers must be at least 1, got {max_papers}")
    store = flow.store
    version, protocol = _draft(flow)
    papers = store.list_papers()[:max_papers]
    if not papers:
        raise TransitionError("the library is empty: upload your papers to try the criteria")
    rows: list[TrialRow] = []
    stopped: str | None = None
    cost = 0.0
    for paper_id in papers:
        row, spent = trial_screen(
            store,
            protocol,
            paper_id,
            runtime,
            tracker,
            checkpoint=CHECKPOINT,  # costs and tool calls are the scoping stage's
            model=model,
            seed=seed,
            send_back_notes=False,  # scoping's notes are for the protocol's drafter
        )
        cost += spent
        if row is None:  # a paper whose retry the budget stopped is not done: left out
            stopped = "budget"
            break
        rows.append(row)
    trial = CriteriaTrial(
        protocol_version=version, rows=tuple(rows), stopped=stopped, cost_usd=cost
    )
    store.append(
        "events",
        Event(
            kind=CRITERIA_TRIED, stage=CHECKPOINT, by=AGENT_ID, data=trial.model_dump(mode="json")
        ),
    )
    return trial


def trial_screen(
    store: Store,
    protocol: Protocol,
    paper_id: str,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    checkpoint: str,
    guide: AdoptedGuide | None = None,
    model: str | None = None,
    seed: int | None = None,
    send_back_notes: bool = True,
    agent_id: str = AGENT_ID,
) -> tuple[TrialRow | None, float]:
    """What the filter agent would decide on one paper, recording no decision.

    The filter's prompt, schema and read-only tools, with ``guide`` after the criteria; a failed
    output is tried once more, as screening does (H7-1). Each call is recorded (``agent.run``,
    costs) under ``checkpoint``, by ``agent_id`` (another id keeps a model check's runs out of the
    filter agent's history, H13-6b).

    Returns:
        The row (``None`` when the budget stopped it before a verdict) and what it cost.
    """
    paper = store.read_paper(paper_id)
    row: TrialRow | None = None
    cost = 0.0
    for _attempt in range(2):
        if tracker.remaining() <= 0:
            return None, cost
        task, tools = build_task(
            store,
            checkpoint,
            SYSTEM_PROMPT,
            tracker,
            messages=[
                Message(role="user", content=paper_message(store, protocol, paper, "", guide))
            ],
            output_schema=SCREENING_OUTPUT_SCHEMA,
            output_rules=screening_output_rules(protocol),
            registry=register_read_tools(ToolRegistry()),  # read only, as the filter agent
            model=model,
            max_turns=8,
            seed=seed,
            by=agent_id,
            send_back_notes=send_back_notes,
        )
        result, usage_known = run_agent(runtime, task, tools, tracker)
        record_agent_run(store, checkpoint, agent_id, result, usage_known=usage_known)
        cost += result.cost_usd
        if result.stop_reason == "budget":
            return None, cost
        row = _row(paper_id, paper.title, result, protocol)
        if row.decision is not None:
            break
    return row, cost


def _row(paper_id: str, title: str, result: AgentResult, protocol: Protocol) -> TrialRow:
    """The trial row for one agent result: its verdict, or why it was not judged."""
    if not result.ok:
        reason = shorten(f"not judged: {result.stop_reason}: {result.error}")
        return TrialRow(paper_id=paper_id, title=title, reason=reason, failure=result.stop_reason)
    try:
        screening = checklist_from_output(result.output, protocol)
    except ScreeningError as exc:
        return TrialRow(
            paper_id=paper_id,
            title=title,
            reason=shorten(f"not judged: invalid_output: {exc}"),
            failure="invalid_output",
        )
    return TrialRow(
        paper_id=paper_id,
        title=title,
        decision=screening.decision,
        criterion=screening.criterion,
        reason=screening.reason,
        confidence=screening.confidence,
        checks=[c.model_dump(mode="json") for c in screening.checks],
    )


def check_trial(flow: ProjectFlow) -> None:
    """Refuse a trial that cannot run, before a job starts (the checks of :func:`try_criteria`).

    Raises:
        TransitionError: as :func:`try_criteria`.
    """
    _draft(flow)
    if not flow.store.list_papers():
        raise TransitionError("the library is empty: upload your papers to try the criteria")


def latest_criteria_trial(store: Store) -> TrialView | None:
    """The latest trial, and whether it tried the latest protocol draft; ``None`` if none ran."""
    for event in reversed(store.read("events")):
        if event.kind == CRITERIA_TRIED:
            trial = CriteriaTrial.model_validate(event.data)
            latest = store.read_latest("protocol")
            current = latest is not None and latest[0] == trial.protocol_version
            return TrialView(trial=trial, current=current)
    return None


def _draft(flow: ProjectFlow) -> tuple[int, Protocol]:
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status != "awaiting_review":
        raise TransitionError(
            "the criteria can be tried while a scoping draft awaits review; the project is at "
            f"{machine.current_checkpoint} ({machine.status})"
        )
    latest = flow.store.read_latest("protocol")
    if latest is None:
        raise TransitionError("there is no protocol draft to try")
    version, text = latest
    protocol = protocol_from_yaml(text)
    if not criterion_ids(protocol):
        raise TransitionError(f"protocol v{version} has no inclusion or exclusion criteria")
    return version, protocol
