"""The query agent: drafts the search plan for the person to approve (SPEC §3.8, gather.search).

One :func:`run_query_agent` call is one agent run at ``gather.search``. The agent reads the brief
(system prompt), the adopted protocol, which databases can run here and the seed papers, may run
``search_database`` pilots, and submits concept blocks and one query per database
(:data:`~literate.core.queryplan.QUERY_AGENT_OUTPUT_SCHEMA`). Code then runs every planned query
once (:data:`CHECK_LIMIT` hits, logged as ``pilot`` search runs by the agent), records each query's
total and which seed papers it found, writes the plan as the next ``searches/plan.vNNN.yaml`` and
submits the checkpoint. Anything short of a valid plan fails the checkpoint with the reason;
nothing is submitted in its place. Approving the queries and running them is H2-4c.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from literate.connectors.base import FACTORIES, ConnectorUnavailableError
from literate.core.flow import (
    ProjectFlow,
    full_runs,
    preview_merge,
    queries_approval,
    require_searching,
)
from literate.core.machine import TransitionError, require_human
from literate.core.models import Event, PaperRecord, SearchRun
from literate.core.queryplan import (
    QUERY_AGENT_OUTPUT_SCHEMA,
    PilotCheck,
    PlannedQuery,
    QueryPlan,
    QueryPlanError,
    found_seeds,
    plan_from_output,
    plan_from_yaml,
    plan_to_yaml,
)
from literate.core.review_config import review_connectors
from literate.core.store_api import Store
from literate.runtime.base import AgentResult, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.tools.read_tools import register_read_tools
from literate.tools.registry import ToolRegistry, shorten
from literate.tools.search_tools import ConnectorProvider, register_search_tools, run_search

CHECKPOINT = "gather.search"
AGENT_ID = "query-agent"
"""The ``by`` on the query agent's transitions, tool calls and search runs."""
FULL_LIMIT = 100
"""Most records one full run keeps (the connectors' limit in v0); the database total is recorded."""
CHECK_LIMIT = 100
"""Hits fetched when code checks a planned query; seed recall is measured on these."""
MAX_SEEDS_SHOWN = 50
MAX_PLAN_CHARS = 20_000
"""Most characters of the previous plan shown to the agent after a send-back."""

_log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the query agent of LITERATE, a literature review assistant.

Your job is to draft the database searches for this review. You propose; the person decides. You
cannot approve anything.

1. From the protocol's review question, its research questions, the questions asked of each paper
   and the inclusion criteria, name the concepts the search must combine (usually 2 to 4) and list
   keywords for each: synonyms, spelling variants and related terms. A research question may need
   a term the review question alone does not suggest.
2. Write one query for every database listed as available, in that database's own syntax: OR the
   terms within a concept, AND the concepts together, and use its field tags where they help (for
   example arXiv `all:` / `ti:` / `abs:`, PubMed `[tiab]` and MeSH terms, Scopus
   `TITLE-ABS-KEY(...)`). Give a short rationale for each query; the person edits them before
   approving.
3. Use search_database to try a query and see its total hit count and first hits. Revise a query
   that finds far too much or too little, or that misses the seed papers listed below.
4. Name the perspectives your queries leave out, in `perspectives`, so the person can decide
   whether the search should cover them. Look for three kinds: another field that studies the same
   thing under its own terms (`field`), other words for a concept that your queries do not use
   (`synonyms`), and work that takes an opposing or critical view and may not use the review's
   framing (`opposing`); use `other` for anything else. For each give a name, why papers from it
   could matter to this review, and terms that would find them. Name only real gaps in your own
   queries; if you find none, leave the list empty and say so in the notes.

If notes from the reviewer are present, the previous plan was sent back: address every note.
Submit the plan with submit_output."""


class SearchOutcome(BaseModel):
    """What one query agent run did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    """``True`` when a plan was written and the checkpoint submitted for review."""
    stop_reason: str
    plan_version: int | None = None
    reason: str | None = None
    """Why the checkpoint failed, when it did."""
    cost_usd: float = 0.0


def database_availability(provider: ConnectorProvider) -> dict[str, str | None]:
    """Every database in :data:`FACTORIES` and why it cannot run here (``None`` when it can)."""
    availability: dict[str, str | None] = {}
    for name in FACTORIES:
        try:
            provider(name).close()
        except ConnectorUnavailableError as exc:
            availability[name] = str(exc)
        except Exception as exc:  # a broken factory makes the database unavailable, visibly
            _log.exception("building the %s connector failed", name)
            availability[name] = shorten(f"unexpected {type(exc).__name__}: {exc}")
        else:
            availability[name] = None
    return availability


def run_query_agent(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    provider: ConnectorProvider | None = None,
    request: str = "",
    model: str | None = None,
    max_turns: int = 12,
    seed: int | None = None,
) -> SearchOutcome:
    """Run the query agent once, check its plan and submit it, or fail the checkpoint.

    Args:
        provider: Builds connectors by database name; by default the environment's, less the
            databases the review turned off
            (:func:`~literate.core.review_config.review_connectors`).
        request: Extra instructions from the person, added to the first message.

    Raises:
        TransitionError: the project is not at ``gather.search``, has no adopted protocol, or the
            checkpoint cannot be drafted (for example it is awaiting review). Nothing is written.
    """
    machine = flow.machine
    store = flow.store
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"the project is at {machine.current_checkpoint!r}, not {CHECKPOINT!r}"
        )
    protocol_version = store.meta.protocol_version
    if protocol_version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    connectors = provider or review_connectors(store)
    if machine.status != "drafting":  # a crashed run left it drafting: resume as is
        flow.start_drafting(CHECKPOINT, by=AGENT_ID)
    seeds = [store.read_paper(paper_id) for paper_id in store.list_papers()]
    availability = database_availability(connectors)
    registry = register_search_tools(register_read_tools(ToolRegistry()), connectors)
    task, tools = build_task(
        store,
        CHECKPOINT,
        SYSTEM_PROMPT,
        tracker,
        messages=[
            Message(
                role="user",
                content=_first_message(store, protocol_version, availability, seeds, request),
            )
        ],
        output_schema=QUERY_AGENT_OUTPUT_SCHEMA,
        output_rules=coverage_rules([name for name, why in availability.items() if why is None]),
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
        draft = plan_from_output(result.output, protocol_version)
    except QueryPlanError as exc:
        return _fail(flow, "invalid_output", f"invalid_output: {exc}", result)
    try:
        plan = check_plan(store, draft, seeds, connectors)
        version = store.write_version("query_plan", plan_to_yaml(plan))
        flow.submit(CHECKPOINT, summary=_summary(plan, version), by=AGENT_ID)
    except Exception as exc:  # the run is paid for; its failure must be recorded, not lost
        _log.exception("checking or writing the query plan failed")
        reason = shorten(f"error: checking or writing the plan failed: {type(exc).__name__}: {exc}")
        return _fail(flow, "error", reason, result)
    return SearchOutcome(
        ok=True, stop_reason=result.stop_reason, plan_version=version, cost_usd=result.cost_usd
    )


def coverage_rules(databases: Sequence[str]) -> dict[str, Any] | None:
    """Output rules that the plan holds a query for each of ``databases`` (the available ones).

    A submission that leaves one out is rejected with a reason naming it, and the agent corrects it.
    """
    if not databases:
        return None
    return {
        "properties": {
            "queries": {
                "allOf": [
                    {
                        "contains": {
                            "$comment": f"has no query for {name}; write one for every "
                            "available database",
                            "properties": {"database": {"const": name}},
                            "required": ["database"],
                        }
                    }
                    for name in databases
                ]
            }
        }
    }


def check_plan(
    store: Store,
    plan: QueryPlan,
    seeds: Sequence[PaperRecord],
    provider: ConnectorProvider,
    *,
    limit: int = CHECK_LIMIT,
    by: str = AGENT_ID,
) -> QueryPlan:
    """``plan`` with each query run once (a logged pilot, recorded as ``by``) and the seed papers
    each one found."""
    seed_ids = tuple(s.id for s in seeds)
    checked: list[PlannedQuery] = []
    found_any: set[str] = set()
    for planned in plan.queries:
        run, records = run_search(
            store,
            provider,
            planned.database,
            planned.query,
            limit,
            protocol_version=plan.protocol_version,
            by=by,
        )
        found = found_seeds(seeds, records)
        found_any |= found
        check = PilotCheck(
            run_id=run.run_id,
            status=run.status,
            reason=run.reason,
            total=run.total,
            returned=run.hits,
            found_seeds=tuple(i for i in seed_ids if i in found),
            missed_seeds=tuple(i for i in seed_ids if i not in found),
        )
        checked.append(planned.model_copy(update={"check": check}))
    return plan.model_copy(
        update={
            "queries": tuple(checked),
            "seeds": seed_ids,
            "recall": len(found_any) / len(seed_ids) if seed_ids else None,
            "missed_seeds": tuple(i for i in seed_ids if i not in found_any),
        }
    )


PLAN_EDITED = "query_plan.edited"
"""The event of a person's edit of the query plan: the new version and the databases changed."""


def prepare_plan_edit(flow: ProjectFlow, queries: Mapping[str, str], by: str) -> QueryPlan:
    """The latest plan with ``queries`` (database -> query text) put in, not yet checked.

    A query for a database the plan has replaces its text (its rationale becomes "Edited by
    ``by``."); one for a database it lacks is added. Other queries stay as they are. Writes
    nothing, so a refusal leaves the project untouched.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        TransitionError: searching is switched off, ``gather.search`` is not awaiting review, it
            has no readable plan, or the latest plan's queries are already approved (their results
            await review).
        QueryPlanError: no queries, an unknown database, or an empty or overlong query.
    """
    require_human(by, "edit the queries")
    require_searching(CHECKPOINT)
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT or machine.status != "awaiting_review":
        raise TransitionError(
            f"queries can be edited while {CHECKPOINT} awaits review; "
            f"the project is at {machine.current_checkpoint} ({machine.status})"
        )
    latest = flow.store.read_latest("query_plan")
    if latest is None:
        raise TransitionError(f"{CHECKPOINT} has no query plan to edit; run the query agent")
    version, text = latest
    approval = queries_approval(flow.store)
    if approval is not None and approval[0] == version:
        raise TransitionError(
            f"the queries of plan v{version} are approved and have run; send the results back "
            "to change them"
        )
    if not queries:
        raise QueryPlanError("no queries to change")
    for name, query in queries.items():
        if name not in FACTORIES:
            raise QueryPlanError(
                f"unknown database {name!r}; expected one of {', '.join(FACTORIES)}"
            )
        if not query.strip():
            raise QueryPlanError(f"the query for {name} is empty")
    plan = plan_from_yaml(text)
    note = f"Edited by {by}."
    try:
        changed = [
            PlannedQuery(database=q.database, query=queries[q.database], rationale=note)
            if q.database in queries and queries[q.database] != q.query
            else q
            for q in plan.queries
        ]
        have = {q.database for q in plan.queries}
        added = [
            PlannedQuery(database=name, query=query, rationale=f"Added by {by}.")
            for name, query in queries.items()
            if name not in have
        ]
        return QueryPlan(**{**plan.model_dump(), "queries": [*changed, *added]})
    except ValidationError as exc:
        problem = exc.errors()[0]
        where = ".".join(str(p) for p in problem["loc"])
        raise QueryPlanError(f"{where}: {problem['msg']}" if where else problem["msg"]) from exc


def edit_query_plan(
    flow: ProjectFlow,
    queries: Mapping[str, str],
    by: str,
    *,
    provider: ConnectorProvider | None = None,
) -> int:
    """Put the person's ``queries`` into the plan, check them again and store the new version.

    The checkpoint stays awaiting review: the person approves the queries afterwards, as with
    the agent's plan. The pilot runs are recorded as ``by``; no LLM is called.

    Returns:
        The new plan version.

    Raises:
        As :func:`prepare_plan_edit`; nothing is written then.
    """
    plan = prepare_plan_edit(flow, queries, by)
    store = flow.store
    previous = store.list_versions("query_plan")[-1]
    seeds = [store.read_paper(paper_id) for paper_id in store.list_papers()]
    checked = check_plan(store, plan, seeds, provider or review_connectors(store), by=by)
    version = store.write_version("query_plan", plan_to_yaml(checked))
    store.append(
        "events",
        Event(
            kind=PLAN_EDITED,
            stage=CHECKPOINT,
            by=by,
            data={"version": version, "from": previous, "databases": sorted(queries)},
        ),
    )
    return version


def _first_message(
    store: Store,
    protocol_version: int,
    availability: dict[str, str | None],
    seeds: Sequence[PaperRecord],
    request: str,
) -> str:
    parts = ["Draft the database searches for this review."]
    if request.strip():
        parts.append(f"The person asks:\n{request.strip()}")
    protocol = store.read_version("protocol", protocol_version)
    parts.append(f"The adopted protocol (v{protocol_version}):\n{protocol.rstrip()}")
    ready = [name for name, reason in availability.items() if reason is None]
    skipped = [f"- {name}: {reason}" for name, reason in availability.items() if reason]
    parts.append("Databases available: " + (", ".join(ready) or "none"))
    if skipped:
        parts.append("Databases that cannot run here:\n" + "\n".join(skipped))
    if seeds:
        shown = [
            f"- {s.title}" + (f" (doi {s.doi})" if s.doi else "") for s in seeds[:MAX_SEEDS_SHOWN]
        ]
        more = len(seeds) - len(shown)
        parts.append(
            "Seed papers already in the library; good queries find them:\n"
            + "\n".join(shown)
            + (f"\n… and {more} more" if more > 0 else "")
        )
    else:
        parts.append("There are no seed papers in the library yet.")
    latest = store.read_latest("query_plan")
    if latest is not None:
        version, text = latest
        previous = text[:MAX_PLAN_CHARS]
        cut = "\n[… cut: the plan is longer than this message allows]" if previous != text else ""
        parts.append(
            f"The latest plan (v{version}), with each query's checked total and the seed papers it "
            f"found and missed. If notes from the reviewer are present, revise it as they ask:\n"
            f"{previous.rstrip()}{cut}"
        )
    return "\n\n".join(parts)


def _summary(plan: QueryPlan, version: int) -> str:
    totals = ", ".join(f"{q.database} {_count(q)}" for q in plan.queries)
    recall = (
        f"; seed recall {len(plan.seeds) - len(plan.missed_seeds)}/{len(plan.seeds)}"
        if plan.recall is not None
        else "; no seed papers"
    )
    return f"query plan v{version}: {len(plan.queries)} queries ({totals}){recall}"


def _count(query: PlannedQuery) -> str:
    check = query.check
    if check is None:
        return "unchecked"
    if check.status != "ok":
        return check.status
    return "total unknown" if check.total is None else f"{check.total} hits"


def _fail(flow: ProjectFlow, stop_reason: str, reason: str, result: AgentResult) -> SearchOutcome:
    flow.fail(CHECKPOINT, reason, by=AGENT_ID)
    return SearchOutcome(ok=False, stop_reason=stop_reason, reason=reason, cost_usd=result.cost_usd)


class SearchResults(BaseModel):
    """What running an approved plan's queries did."""

    model_config = ConfigDict(frozen=True)

    plan_version: int
    runs: tuple[SearchRun, ...]
    """The plan's full runs, one per query, in plan order."""
    summary: str


def run_searches(
    flow: ProjectFlow, provider: ConnectorProvider | None = None, *, limit: int = FULL_LIMIT
) -> SearchResults:
    """Run every query of the approved plan once (``full`` runs) and submit the results.

    The runs are by the person who approved the queries and tagged with the plan version; each keeps
    the records it returned. A database that cannot run, or a search that fails, is a recorded
    ``skipped`` or ``failed`` run, never a silent gap. After a crash, the queries without a run are
    run again and a query whose run ``failed`` is tried once more; ``ok`` and ``skipped`` runs stand
    (a database without its key will not gain one by retrying). If something breaks before the
    results are submitted (a store error, a full disk), the checkpoint fails with the reason and the
    next call resumes. No model is called.

    Raises:
        TransitionError: ``gather.search`` is not drafting (or failed) under a current queries
            approval, or its latest plan is not the approved one. Nothing is written.
    """
    machine = flow.machine
    store = flow.store
    if machine.current_checkpoint != CHECKPOINT or machine.status not in ("drafting", "failed"):
        raise TransitionError(
            f"searches run while {CHECKPOINT} is drafting after its queries were approved; "
            f"the project is at {machine.current_checkpoint} ({machine.status})"
        )
    approval = queries_approval(store)
    latest = store.read_latest("query_plan")
    if approval is None or latest is None or approval[0] != latest[0]:
        raise TransitionError(
            "the latest query plan is not approved; run the query agent, then approve its queries"
        )
    version, approver = approval
    if machine.status == "failed":  # an earlier attempt broke: resume
        flow.start_drafting(CHECKPOINT, by=approver)
    try:
        plan = plan_from_yaml(latest[1])
        connectors = provider or review_connectors(store)
        # keyed by database: a plan has at most one query per database (QueryPlan enforces it)
        done = {run.database for run in full_runs(store, version) if run.status != "failed"}
        for planned in plan.queries:
            if planned.database in done:
                continue
            run_search(
                store,
                connectors,
                planned.database,
                planned.query,
                limit,
                protocol_version=plan.protocol_version,
                by=approver,
                kind="full",
                plan_version=version,
            )
        # later ids win; one query per database, as above
        newest = {run.database: run for run in full_runs(store, version)}
        runs = tuple(newest[q.database] for q in plan.queries if q.database in newest)
        preview = preview_merge(store, version)
        summary = _results_summary(
            version, runs, new=len(preview.added), duplicates=preview.duplicates
        )
        flow.submit(CHECKPOINT, summary=summary, by=approver)
    except Exception as exc:  # recorded; the next call resumes where this one stopped
        _log.exception("running the queries of plan v%s failed", version)
        flow.fail(
            CHECKPOINT,
            shorten(f"error: running the queries failed: {type(exc).__name__}: {exc}"),
            by=approver,
        )
        raise
    return SearchResults(plan_version=version, runs=runs, summary=summary)


def _results_summary(version: int, runs: Sequence[SearchRun], *, new: int, duplicates: int) -> str:
    parts = []
    for run in runs:
        if run.status != "ok":
            parts.append(f"{run.database} {run.status}")
        else:
            total = "unknown" if run.total is None else str(run.total)
            parts.append(f"{run.database} {run.hits} of {total}")
    records = sum(run.hits for run in runs)
    return (
        f"results of plan v{version}: {records} records ({', '.join(parts)}); "
        f"{new} new after removing {duplicates} duplicates"
    )


def queries_ready(flow: ProjectFlow) -> bool:
    """Whether ``run gather.search`` now runs the approved queries rather than the query agent.

    True while ``gather.search`` is drafting (or failed) and its latest plan is the approved one,
    the state :meth:`~literate.core.flow.ProjectFlow.approve_queries` leaves.
    """
    approval = queries_approval(flow.store)
    latest = flow.store.list_versions("query_plan")
    return (
        flow.machine.current_checkpoint == CHECKPOINT
        and flow.machine.status in ("drafting", "failed")
        and approval is not None
        and bool(latest)
        and approval[0] == latest[-1]
    )
