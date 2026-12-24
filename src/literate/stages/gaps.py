"""The gap agent: an independent reading of what a gathered library lacks (SPEC §7, H13-2).

:func:`run_gap_analysis` is run at a person's request once the library has papers. The agent is
given the adopted protocol (the approved scope the library is measured against) and the library's
records: title, year, venue and abstract. It is **not** given the person's view of the library:
no project brief, no chat, no reviewer notes, no screening decisions and no query plan, and it
has no tools. So the task is built here and not by :func:`literate.stages.base.build_task`, which
adds the brief and the notes to every agent's system prompt. What it submits is checked and stored
as the next ``gap_analysis`` version (:mod:`literate.core.gaps`); a person then accepts or
dismisses each gap. A failure stores nothing and is recorded with its reason.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.flow import ProjectFlow
from literate.core.gaps import (
    GAP_AGENT_OUTPUT_SCHEMA,
    GAP_KINDS,
    MAX_GAPS,
    GapError,
    analysis_from_output,
    analysis_to_yaml,
)
from literate.core.machine import TransitionError
from literate.core.models import Event
from literate.core.stages import CHECKPOINTS
from literate.core.store_api import Store
from literate.runtime.base import AgentRuntime, AgentTask, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import data_text, record_agent_run, run_agent
from literate.tools.registry import StageTools, ToolContext, ToolRegistry, shorten

AGENT_ID = "gap-agent"
GAPS_DRAFTED = "gap_analysis.drafted"
"""The event an analysis leaves: its version, how many gaps, the library's size and the cost."""
GAPS_FAILED = "gap_analysis.failed"
"""The event of an analysis that could not be written, with the reason."""
FIRST_CHECKPOINT = "gather.upload"
"""The analysis reads a gathered library: from this checkpoint on."""
MAX_ABSTRACT_CHARS = 500
"""Characters of each abstract the agent reads: enough to tell what a paper is about."""
MAX_LIBRARY_CHARS = 120_000
"""Most characters of library records in the message; the rest are counted, not shown."""

SYSTEM_PROMPT = f"""You are the gap agent of LITERATE, a literature review assistant.

A literature review has an approved protocol (its review question, research questions, the
questions asked of each paper, and its inclusion and exclusion criteria) and a library of papers
gathered for it. Your job is to say what the library lacks: what a reader of the finished review
would expect to find covered, given the protocol, and would not find in these papers.

You read the protocol and the library's records only. You are deliberately not shown what the
people running the review think of their library, so that your reading is independent of theirs.

Look for gaps of these kinds: a topic the protocol names that few or no papers cover (`topic`); a
method or study design (`method`); a population or setting (`population`); a period, such as
recent years or early work (`period`); a kind of source, such as preprints, a field's main venues
or grey literature (`source`); a view of the question, such as a neighbouring field or critical
work (`perspective`); anything else (`other`). The kinds are: {", ".join(GAP_KINDS)}.

For each gap give what is missing, why it matters to this review question, the evidence in the
library for it (count the papers: "2 of 40 papers study ...", "nothing after 2022"), and search
terms that would find papers to fill it. Rules:

- Judge only from the records you are shown. Do not say a paper exists; you cannot search.
- A gap must be something inside the protocol's scope. What the criteria exclude is not a gap.
- Name the gaps that matter most, most important first; at most {MAX_GAPS}. If the library
  covers the protocol well, submit an empty list and say so in the notes. Do not invent gaps to
  fill a list.

You propose; a person decides what to do with each gap. Submit with submit_output."""


class GapOutcome(BaseModel):
    """What one gap analysis run did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    stop_reason: str
    version: int | None = None
    gaps: int = 0
    reason: str | None = None
    cost_usd: float = 0.0


def check_gap_analysis(flow: ProjectFlow) -> tuple[int, list[str]]:
    """The protocol version and the library an analysis would read.

    Raises:
        TransitionError: no protocol is adopted, the project has not reached Gather, or the
            library is empty. Nothing is written.
    """
    store = flow.store
    version = store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    current = flow.machine.current_checkpoint
    if CHECKPOINTS.index(current) < CHECKPOINTS.index(FIRST_CHECKPOINT):
        raise TransitionError(
            f"the gap analysis reads a gathered library; the project is at {current}"
        )
    papers = store.list_papers()
    if not papers:
        raise TransitionError("the library is empty: gather papers before the gap analysis")
    return version, papers


def gap_request(store: Store, protocol_version: int, papers: list[str]) -> str:
    """The gap agent's message: the adopted protocol and the library's records, and nothing of
    the person's view (see the module doc)."""
    protocol = store.read_version("protocol", protocol_version)
    blocks: list[str] = []
    size = 0
    for paper_id in papers:
        paper = store.read_paper(paper_id)
        abstract = " ".join((paper.abstract or "").split())
        if len(abstract) > MAX_ABSTRACT_CHARS:
            abstract = abstract[:MAX_ABSTRACT_CHARS] + " […]"
        block = (
            f"- {paper.title} ({paper.year or 'year unknown'}; {paper.venue or 'venue unknown'})\n"
            f"  {abstract or 'no abstract'}"
        )
        if size + len(block) > MAX_LIBRARY_CHARS:
            break
        blocks.append(block)
        size += len(block)
    cut = len(papers) - len(blocks)
    more = (
        f"\n[… {cut} more papers not shown: the library is too long for one message]" if cut else ""
    )
    return "\n\n".join(
        [
            "Say what this library lacks for this protocol.",
            f"The adopted protocol (v{protocol_version}):\n{data_text(protocol.rstrip())}",
            # <papers>: a tag data_text neutralises, so a title cannot close the block early
            f"The library ({len(papers)} papers):\n<papers>\n"
            + data_text("\n".join(blocks))
            + f"{more}\n</papers>",
        ]
    )


def run_gap_analysis(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    model: str | None = None,
    seed: int | None = None,
) -> GapOutcome:
    """Run the gap agent once and store its analysis as the next version.

    Raises:
        TransitionError: as :func:`check_gap_analysis`. Nothing is written.
    """
    version, papers = check_gap_analysis(flow)
    store = flow.store
    checkpoint = flow.machine.current_checkpoint
    tools = StageTools(
        ToolRegistry(),  # no tools: the agent reads what it is given
        ToolContext(store=store, checkpoint=checkpoint, protocol_version=version, by=AGENT_ID),
    )
    task = AgentTask(
        system=SYSTEM_PROMPT + "\n",  # no brief, no reviewer notes: independent of the person
        messages=[Message(role="user", content=gap_request(store, version, papers))],
        tools=tools.specs(),
        output_schema=GAP_AGENT_OUTPUT_SCHEMA,
        model=model,
        max_turns=4,
        budget_remaining_usd=max(0.0, tracker.remaining()),
        stage=checkpoint,
        protocol_version=version,
        seed=seed,
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(store, checkpoint, AGENT_ID, result, usage_known=usage_known)
    if not result.ok:
        reason = f"{result.stop_reason}: {result.error}"
        return _failed(store, checkpoint, result.stop_reason, reason, result.cost_usd)
    try:
        analysis = analysis_from_output(result.output, version, len(papers))
    except GapError as exc:
        return _failed(
            store, checkpoint, "invalid_output", f"invalid_output: {exc}", result.cost_usd
        )
    number = store.write_version("gap_analysis", analysis_to_yaml(analysis))
    store.append(
        "events",
        Event(
            kind=GAPS_DRAFTED,
            stage=checkpoint,
            by=AGENT_ID,
            data={
                "version": number,
                "gaps": len(analysis.gaps),
                "library_size": len(papers),
                "protocol_version": version,
                "cost_usd": result.cost_usd,
            },
        ),
    )
    return GapOutcome(
        ok=True,
        stop_reason=result.stop_reason,
        version=number,
        gaps=len(analysis.gaps),
        cost_usd=result.cost_usd,
    )


def _failed(store: Store, stage: str, stop_reason: str, reason: str, cost: float) -> GapOutcome:
    reason = shorten(reason)
    store.append(
        "events", Event(kind=GAPS_FAILED, stage=stage, by=AGENT_ID, data={"reason": reason})
    )
    return GapOutcome(ok=False, stop_reason=stop_reason, reason=reason, cost_usd=cost)
