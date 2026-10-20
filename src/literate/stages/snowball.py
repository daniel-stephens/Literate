"""The snowball step: candidates from citation lookups, and the agent's selection (SPEC §3.8).

One :func:`run_snowball` call drafts ``gather.snowball``. Code looks up the references and citations
of every library paper in each snowball source (logged search runs by :data:`AGENT_ID`), drops what
is already in the library, and orders the candidates (found by more seeds first). The snowball agent
then reads the protocol and the first :data:`MAX_SHOWN` candidates and proposes which belong in the
review, each with a reason. Code checks the ids, writes ``searches/snowball.vNNN.yaml`` and submits
the checkpoint. With no candidates the agent is not called. Any failure fails the checkpoint with
the reason, and no draft is written. Approving it adds the selection to the library (H2-6c).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.dedupe import dedupe
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import PaperRecord, SearchRun
from literate.core.review_config import review_connectors
from literate.core.snowball import (
    MAX_ABSTRACT,
    MAX_PROBLEMS,
    SNOWBALL_OUTPUT_SCHEMA,
    Candidate,
    FoundBy,
    LookupCounts,
    SnowballDraft,
    SnowballError,
    draft_to_yaml,
    selection_from_output,
)
from literate.core.store import ProjectStore
from literate.runtime.base import AgentResult, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.tools.read_tools import register_read_tools
from literate.tools.registry import ToolRegistry, shorten
from literate.tools.search_tools import ConnectorProvider
from literate.tools.snowball_tools import (
    LOOKUP_LIMIT_MAX,
    SNOWBALL_SOURCES,
    register_snowball_tools,
    run_citation_lookup,
)

CHECKPOINT = "gather.snowball"
AGENT_ID = "snowball-agent"
"""The ``by`` on the snowball step's transitions, tool calls and lookups."""
LOOKUP_LIMIT = 20
"""Records per lookup: each seed's references and its citations, in each source."""
MAX_SHOWN = 300
"""Most candidates shown to the agent; the rest are kept in the draft as not shown."""
MAX_DRAFT_CHARS = 20_000

_log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the snowball agent of LITERATE, a literature review assistant.

The papers below were found by following the references and citations of the papers already in
the library. Your job is to propose which of them belong in this review. You propose; the person
decides. You cannot approve anything.

Read the protocol's review question and inclusion and exclusion criteria, then select the candidates
that are likely to meet them, each with a one-sentence reason that names the criterion. Leave out
what is clearly off-topic. When the title alone is not enough, you may call fetch_references or
fetch_citations, but prefer judging from what is shown. Use the candidate ids exactly as given.

If notes from the reviewer are present, the previous selection was sent back: address every note.
Submit with submit_output."""


class SnowballOutcome(BaseModel):
    """What one snowball run did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    """``True`` when a draft was written and the checkpoint submitted for review."""
    stop_reason: str
    draft_version: int | None = None
    candidates: int = 0
    selected: int = 0
    reason: str | None = None
    cost_usd: float = 0.0


def run_snowball(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    provider: ConnectorProvider | None = None,
    limit: int = LOOKUP_LIMIT,
    request: str = "",
    model: str | None = None,
    max_turns: int = 8,
    seed: int | None = None,
) -> SnowballOutcome:
    """Look up candidates, have the agent select from them, write the draft and submit it.

    When no lookup succeeds and at least one failed (the sources are down), the checkpoint fails
    with the reasons. When every lookup was skipped (no seed has an id the sources know), the draft
    is submitted with ``stop_reason: no_lookups`` and its summary says so.

    Raises:
        TransitionError: the project is not at ``gather.snowball``, has no adopted protocol, or the
            checkpoint cannot be drafted (for example it awaits review). Nothing is written.
        ValueError: ``limit`` outside 1..:data:`~literate.tools.snowball_tools.LOOKUP_LIMIT_MAX`.
            Nothing is written.
    """
    if not 1 <= limit <= LOOKUP_LIMIT_MAX:
        raise ValueError(f"limit must be between 1 and {LOOKUP_LIMIT_MAX}, got {limit}")
    machine = flow.machine
    store = flow.store
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"the project is at {machine.current_checkpoint!r}, not {CHECKPOINT!r}"
        )
    protocol_version = store.meta.protocol_version
    if protocol_version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    connectors = provider or review_connectors(store)  # a bad config.yaml fails before drafting
    if machine.status != "drafting":  # a crashed run left it drafting: resume as is
        flow.start_drafting(CHECKPOINT, by=AGENT_ID)
    try:
        library = [store.read_paper(paper_id) for paper_id in store.list_papers()]
        runs = lookup_all(store, connectors, library, limit, protocol_version)
        draft = candidates_draft(library, runs, protocol_version)
    except Exception as exc:  # recorded; the next run starts the lookups again
        _log.exception("the snowball lookups failed")
        return _fail(flow, "error", shorten(f"error: the lookups failed: {exc}"), None)
    counts = draft.lookup_counts
    if counts.ok == 0 and counts.failed:
        problems = "; ".join(draft.lookup_problems)
        reason = f"error: no lookup succeeded ({_counts(counts)}): {problems}"
        return _fail(flow, "error", shorten(reason), None)
    if counts.ok == 0:
        return _write_and_submit(flow, draft, "no_lookups", None)
    if not draft.candidates:
        return _write_and_submit(flow, draft, "no_candidates", None)
    registry = register_snowball_tools(register_read_tools(ToolRegistry()), connectors)
    task, tools = build_task(
        store,
        CHECKPOINT,
        SYSTEM_PROMPT,
        tracker,
        messages=[Message(role="user", content=_first_message(store, draft, request))],
        output_schema=SNOWBALL_OUTPUT_SCHEMA,
        registry=registry,
        model=model,
        max_turns=max_turns,
        seed=seed,
        by=AGENT_ID,
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)
    if not result.ok:
        return _fail(flow, result.stop_reason, f"{result.stop_reason}: {result.error}", result)
    try:
        selected = selection_from_output(result.output, draft)
    except SnowballError as exc:
        return _fail(flow, "invalid_output", f"invalid_output: {exc}", result)
    return _write_and_submit(flow, selected, result.stop_reason, result)


def lookup_all(
    store: ProjectStore,
    provider: ConnectorProvider,
    seeds: Sequence[PaperRecord],
    limit: int,
    protocol_version: int,
) -> list[SearchRun]:
    """References, then citations, of every seed in every snowball source, as logged runs."""
    runs: list[SearchRun] = []
    for paper in seeds:
        for database in SNOWBALL_SOURCES:
            for direction in ("references", "citations"):
                run, _ = run_citation_lookup(
                    store,
                    provider,
                    database,
                    paper.id,
                    direction,
                    limit,
                    protocol_version=protocol_version,
                    by=AGENT_ID,
                )
                runs.append(run)
    return runs


def candidates_draft(
    library: Sequence[PaperRecord], runs: Sequence[SearchRun], protocol_version: int
) -> SnowballDraft:
    """The draft before selection: every new record once, with what found it, best first."""
    found: dict[str, list[FoundBy]] = {}
    for run in runs:
        if run.seed_paper is None or run.kind not in ("references", "citations"):
            continue
        direction: Literal["references", "citations"] = (
            "references" if run.kind == "references" else "citations"
        )
        for record in run.records:
            found.setdefault(record.id, []).append(
                FoundBy(
                    seed=run.seed_paper,
                    direction=direction,
                    database=run.database,
                    run_id=run.run_id,
                )
            )
    incoming = [record for run in runs for record in run.records]
    result = dedupe(library, incoming)
    merged_into: dict[str, list[str]] = {}
    for duplicate, kept in result.merged:
        merged_into.setdefault(kept, []).append(duplicate)
    candidates = []
    for record in result.added:
        sources = [*found.get(record.id, [])]
        for other in merged_into.get(record.id, []):
            if other != record.id:  # a record found twice under one id is merged into itself
                sources.extend(found.get(other, []))
        candidates.append((record, tuple(dict.fromkeys(sources))))
    order = sorted(
        range(len(candidates)),
        key=lambda i: (-len({f.seed for f in candidates[i][1]}), i),
    )
    problems = dict.fromkeys(r.reason or "no reason" for r in runs if r.status == "failed")
    return SnowballDraft(
        protocol_version=protocol_version,
        lookups=tuple(run.run_id for run in runs),
        lookup_counts=LookupCounts(
            ok=sum(r.status == "ok" for r in runs),
            failed=sum(r.status == "failed" for r in runs),
            skipped=sum(r.status == "skipped" for r in runs),
        ),
        lookup_problems=tuple(shorten(p, 300) for p in list(problems)[:MAX_PROBLEMS]),
        candidates=tuple(
            Candidate(
                id=candidates[i][0].id,
                title=candidates[i][0].title,
                year=candidates[i][0].year,
                doi=candidates[i][0].doi,
                venue=candidates[i][0].venue,
                found_by=candidates[i][1],
                shown=rank < MAX_SHOWN,
                abstract=_cut(candidates[i][0].abstract),
            )
            for rank, i in enumerate(order)
        ),
    )


def _first_message(store: ProjectStore, draft: SnowballDraft, request: str) -> str:
    parts = ["Propose which of these candidates belong in the review."]
    if request.strip():
        parts.append(f"The person asks:\n{request.strip()}")
    protocol = store.read_version("protocol", draft.protocol_version)
    parts.append(f"The adopted protocol (v{draft.protocol_version}):\n{protocol.rstrip()}")
    lines = []
    for candidate in (c for c in draft.candidates if c.shown):
        via = ", ".join(sorted({f"{f.direction} of {f.seed}" for f in candidate.found_by}))
        head = f"- {candidate.id}: {candidate.title}"
        head += f" ({candidate.year})" if candidate.year else ""
        head += f", {candidate.venue}" if candidate.venue else ""
        lines.append(f"{head}\n  found as: {via}")
        if candidate.abstract:
            lines.append(f"  abstract: {candidate.abstract}")
    shown = sum(1 for c in draft.candidates if c.shown)
    hidden = len(draft.candidates) - shown
    more = f", {hidden} more not shown" if hidden else ""
    parts.append(f"Candidates ({shown} shown{more}):\n" + "\n".join(lines))
    latest = store.read_latest("snowball")
    if latest is not None:
        version, text = latest
        previous = text[:MAX_DRAFT_CHARS]
        cut = "\n[… cut]" if previous != text else ""
        parts.append(
            f"The latest snowball draft (v{version}). If notes from the reviewer are present, "
            f"revise its selection as they ask:\n{previous.rstrip()}{cut}"
        )
    return "\n\n".join(parts)


def _cut(abstract: str | None) -> str | None:
    """The first :data:`MAX_ABSTRACT` characters of ``abstract`` on one line, ``…`` when cut."""
    if not abstract or not abstract.strip():
        return None
    text = " ".join(abstract.split())
    cut = text[:MAX_ABSTRACT]
    return cut + ("…" if cut != text else "")


def _counts(counts: LookupCounts) -> str:
    return f"{counts.ok} ok, {counts.failed} failed, {counts.skipped} skipped"


def _write_and_submit(
    flow: ProjectFlow, draft: SnowballDraft, stop_reason: str, result: AgentResult | None
) -> SnowballOutcome:
    cost = result.cost_usd if result is not None else 0.0
    try:
        version = flow.store.write_version("snowball", draft_to_yaml(draft))
        lookups = f"{len(draft.lookups)} lookups ({_counts(draft.lookup_counts)})"
        if not draft.lookups:
            lookups = "the library is empty, so nothing was looked up"
        elif draft.lookup_counts.ok == 0:
            lookups += ", none succeeded, so nothing was looked up"
        summary = (
            f"snowball v{version}: {lookups}, {len(draft.candidates)} new candidates, "
            f"{len(draft.selected)} selected"
        )
        flow.submit(CHECKPOINT, summary=summary, by=AGENT_ID)
    except Exception as exc:  # the run may be paid for; its failure must be recorded
        _log.exception("writing or submitting the snowball draft failed")
        reason = shorten(f"error: writing the snowball draft failed: {type(exc).__name__}: {exc}")
        return _fail(flow, "error", reason, result)
    return SnowballOutcome(
        ok=True,
        stop_reason=stop_reason,
        draft_version=version,
        candidates=len(draft.candidates),
        selected=len(draft.selected),
        cost_usd=cost,
    )


def _fail(
    flow: ProjectFlow, stop_reason: str, reason: str, result: AgentResult | None
) -> SnowballOutcome:
    flow.fail(CHECKPOINT, reason, by=AGENT_ID)
    cost = result.cost_usd if result is not None else 0.0
    return SnowballOutcome(ok=False, stop_reason=stop_reason, reason=reason, cost_usd=cost)
