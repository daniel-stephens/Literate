"""Query help: the query agent drafts one query per picked database, for the person to run there
(#960, SPEC §3.8 "Query help"; the owner's request of 2026-12-28).

One :func:`run_query_help` call is one agent run. The agent reads the adopted protocol, the picked
databases with each one's notes (:data:`~literate.core.databases.DATABASES`) and, when there is
one, the latest saved plan, and submits concept blocks, perspectives and one query per picked
database. It has no tools: no database is called and no query is checked. The plan is written
as the next ``query_help`` version (``searches/help.vNNN.yaml``), with each query a person wrote
kept as #595 keeps them (:func:`~literate.core.queryplan.keep_own_queries`).

It is not a checkpoint: a run, ok or failed, never moves the stage machine, so it cannot hold up
approving the library. A failure is recorded as a ``query_help.failed`` event with the reason;
nothing is written in place of a plan.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, Final

import jsonschema
from pydantic import BaseModel, ConfigDict, ValidationError

from literate.core.databases import DATABASES
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError, require_human
from literate.core.models import Event
from literate.core.queryplan import (
    MAX_QUERY,
    QUERY_AGENT_OUTPUT_SCHEMA,
    QUERY_HELP_KIND,
    PlannedQuery,
    QueryPlan,
    QueryPlanError,
    keep_own_queries,
    own_queries,
    plan_from_yaml,
    plan_to_yaml,
    query_key,
)
from literate.core.store_api import Store
from literate.runtime.base import AgentResult, AgentRuntime, Message
from literate.runtime.cost import CostTracker
from literate.stages.base import build_task, record_agent_run, run_agent
from literate.tools.registry import ToolRegistry, shorten

AGENT_ID = "query-agent"
KIND: Final = QUERY_HELP_KIND
"""The store's document kind of a query-help plan."""
CHECKPOINT = "gather.upload"
"""Query help is drafted and saved while the project is here, as imports are."""
DRAFTED = "query_help.drafted"
FAILED = "query_help.failed"
OPERATORS = r"\b(?:AND|OR|NOT)\b|[()]"
"""An operator or bracket, which a plain-words database reads as words to match."""
_log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the query agent of LITERATE, a literature review assistant.

Your job is to draft database searches that the person will run themselves, in each database's own
search page. You cannot run a query: write each so it works there as it stands.

1. From the protocol's review question, its research questions, the questions asked of each paper
   and the inclusion criteria, name the core concepts the search must combine: the two or three
   ideas that every relevant paper has to mention in its title or abstract, usually what is
   studied and what is done to it or measured about it.
   - Every concept is ANDed with the others, so each extra one loses relevant papers. Do not make
     a concept of something a relevant paper may leave unsaid: its study design, its setting, its
     data sets, the outcomes it reports, or its dates; nor of the general field. The person
     screens for those, and sets dates with the database's own filter.
   - When one concept joins two ideas, make it two concepts. Keep each concept to ways of saying
     that one idea.
   - List keywords for each concept generously: synonyms, spelling variants, related terms and
     every word form. Use single words where a single word carries the idea, and write a word
     with several endings once as a stem with a trailing * (predict*). The concepts' `terms` are
     the keywords the person reads and edits: always write them with stems.
2. Write one query for every database listed below, in that database's own syntax and field
   tags, as its notes describe: OR the terms within a concept, AND the concepts together. Keep
   the stems' * where the database takes one; where it takes none, write the two or three
   commonest word forms instead. Where a database reads plain words, give that query as words
   alone, with no AND, OR or brackets. Keep a query within the length its database reads in
   full, by leaving out its least useful terms, never a concept. A systematic search must not
   miss relevant papers: when in doubt, prefer the query that finds too much. Give a short
   rationale for each query.
3. Name the perspectives your queries leave out, in `perspectives`: another field that studies
   the same thing under its own terms (`field`), other words for a concept (`synonyms`), and work
   that takes an opposing or critical view (`opposing`); `other` for anything else. For each give
   a name, why papers from it could matter, and terms that would find them. If you find none,
   leave the list empty and say so in the notes.

When a saved plan is given, revise it: start from its concepts and keywords, which the person may
have edited, and change them only as the person asks or where they are clearly wrong.
Submit the plan with submit_output."""


class QueryHelpOutcome(BaseModel):
    """What one query help run did."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    stop_reason: str
    version: int | None = None
    """The plan version written, when ``ok``."""
    reason: str | None = None
    cost_usd: float = 0.0


def picked(databases: Sequence[str]) -> list[str]:
    """``databases`` in the catalogue's order, once each.

    Raises:
        ValueError: none given, or one not in :data:`~literate.core.databases.DATABASES`.
    """
    unknown = sorted(set(databases) - DATABASES.keys())
    if unknown:
        raise ValueError(f"unknown database {', '.join(unknown)}; expected {', '.join(DATABASES)}")
    if not databases:
        raise ValueError("pick at least one database")
    return [d for d in DATABASES if d in databases]


def check_writable(flow: ProjectFlow) -> int:
    """The adopted protocol's version, when query help may be drafted or saved now.

    Raises:
        TransitionError: the project is not at ``gather.upload`` or has no adopted protocol.
    """
    at = flow.machine.current_checkpoint
    if at != CHECKPOINT:
        raise TransitionError(f"query help is drafted and saved at {CHECKPOINT}, not at {at}")
    version = flow.store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    return version


def latest_help(store: Store) -> tuple[int, QueryPlan] | None:
    """The latest query-help plan and its version; ``None`` before the first.

    Raises:
        QueryPlanError: the latest version cannot be read.
    """
    latest = store.read_latest(KIND)
    if latest is None:
        return None
    return latest[0], plan_from_yaml(latest[1])


def output_schema(databases: Sequence[str]) -> dict[str, Any]:
    """The query agent's output schema with its databases limited to ``databases``."""
    schema = copy.deepcopy(QUERY_AGENT_OUTPUT_SCHEMA)
    queries = schema["properties"]["queries"]
    queries["maxItems"] = len(databases)
    queries["items"]["properties"]["database"]["enum"] = list(databases)
    return schema


def output_rules(databases: Sequence[str]) -> dict[str, Any]:
    """Rules the agent's output is checked against, each sent back with its reason while the
    agent can correct it: a query for every database, at most one on each, no ``*`` where a
    database takes none, no operators where it reads plain words, and no longer than a database
    reads in full."""
    each: list[dict[str, Any]] = []
    for name in databases:
        info = DATABASES[name]
        bans: list[tuple[str, dict[str, Any]]] = []
        if not info.wildcard:
            bans.append((f"holds a *, which {info.label} does not take", {"pattern": r"\*"}))
        if info.plain_words:
            bans.append(
                (
                    f"holds AND, OR, NOT or a bracket: give {info.label} plain words",
                    {"pattern": OPERATORS},
                )
            )
        if info.max_query:
            limit = {"minLength": info.max_query + 1}
            bans.append(
                (f"is longer than the {info.max_query} characters {info.label} reads", limit)
            )
        for why, query in bans:
            each.append(
                {
                    "if": {"properties": {"database": {"const": name}}, "required": ["database"]},
                    "then": {
                        "not": {
                            "$comment": f"the query for {name} {why}",
                            "properties": {"query": query},
                            "required": ["query"],
                        }
                    },
                }
            )
    rules: list[dict[str, Any]] = []
    for name in databases:
        present = {"properties": {"database": {"const": name}}, "required": ["database"]}
        rules.append({"contains": {"$comment": f"has no query for {name}", **present}})
        rules.append(
            {
                "not": {
                    "$comment": f"has two queries for {name}: give one",
                    "contains": present,
                    "minContains": 2,
                }
            }
        )
    queries: dict[str, Any] = {"allOf": rules}
    if each:
        queries["items"] = {"allOf": each}
    return {"properties": {"queries": queries}}


def request_message(
    store: Store, protocol_version: int, databases: Sequence[str], request: str
) -> str:
    """The agent's first message: what to do, the person's instructions, the protocol, the
    databases with their notes, and the saved plan when there is one."""
    saved = latest_help(store)
    parts = [
        "Revise the queries for this review." if saved else "Draft the queries for this review."
    ]
    if request.strip():
        parts.append(f"The person asks:\n{request.strip()}")
    protocol = store.read_version("protocol", protocol_version)
    parts.append(f"The adopted protocol (v{protocol_version}):\n{protocol.rstrip()}")
    notes = []
    for name in databases:
        info = DATABASES[name]
        notes.append(
            f"- {name} ({info.label}): {info.syntax} Field tags: {'; '.join(info.fields)}."
        )
    parts.append("Write one query for each of these databases:\n" + "\n".join(notes))
    parts.append(f"Each query: at most {MAX_QUERY} characters.")
    if saved:
        version, plan = saved
        concepts = "\n".join(f"- {c.name}: {', '.join(c.terms)}" for c in plan.concepts)
        parts.append(f"The saved plan (v{version}). Its concepts and keywords:\n{concepts}")
        own = own_queries(plan)
        if own:
            parts.append(
                "The person wrote or ran these queries themselves; they are kept as they are. "
                "Write "
                "your own one query per database beside them:\n"
                + "\n".join(f"- {q.database}: {q.query}" for q in own)
            )
    return "\n\n".join(parts)


def plan_from_agent(output: Any, protocol_version: int, databases: Sequence[str]) -> QueryPlan:
    """The agent's output as a plan of the picked ``databases``, written by the agent.

    Raises:
        QueryPlanError: the output breaks the schema or the plan model.
    """
    try:
        jsonschema.validate(output, output_schema(databases))
        return QueryPlan.model_validate(
            {
                **output,
                "protocol_version": protocol_version,
                "databases": list(databases),
                "by": AGENT_ID,
            }
        )
    except (jsonschema.ValidationError, ValidationError) as exc:
        raise QueryPlanError(f"invalid query agent output: {shorten(str(exc))}") from exc


def run_query_help(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    databases: Sequence[str],
    *,
    request: str = "",
    model: str | None = None,
    seed: int | None = None,
) -> QueryHelpOutcome:
    """Draft, or revise, the query-help plan for ``databases`` and write it as the next version.

    The stage machine is not touched, whatever the run does.

    Raises:
        TransitionError: as :func:`check_writable`.
        ValueError: as :func:`picked`.
        QueryPlanError: the saved plan cannot be read, so the person's queries cannot be kept.
        BriefMissingError: the project has no brief (from :func:`build_task`).
        Nothing is written in any of these cases.
    """
    protocol_version = check_writable(flow)
    chosen = picked(databases)
    store = flow.store
    saved = latest_help(store)
    task, tools = build_task(
        store,
        CHECKPOINT,
        SYSTEM_PROMPT,
        tracker,
        messages=[
            Message(role="user", content=request_message(store, protocol_version, chosen, request))
        ],
        output_schema=output_schema(chosen),
        output_rules=output_rules(chosen),
        registry=ToolRegistry(),  # no tools: no database is called
        model=model,
        max_turns=4,
        max_output_tokens=8192,  # up to ten queries with rationales, concepts and perspectives
        seed=seed,
        by=AGENT_ID,
        send_back_notes=False,  # the library's send-back notes are not about the queries
    )
    result, usage_known = run_agent(runtime, task, tools, tracker)
    record_agent_run(store, CHECKPOINT, AGENT_ID, result, usage_known=usage_known)
    if not result.ok:
        return _failed(store, result.stop_reason, f"{result.stop_reason}: {result.error}", result)
    try:
        draft = plan_from_agent(result.output, protocol_version, chosen)
        plan = keep_own_queries(draft, saved[1] if saved else None)
    except QueryPlanError as exc:
        return _failed(store, "invalid_output", f"invalid_output: {exc}", result)
    kept = {query_key(q.database, q.query) for q in plan.queries}
    left_out = sorted(  # the person's own queries fill these databases (#595)
        {q.database for q in draft.queries if query_key(q.database, q.query) not in kept}
    )
    try:
        version = store.write_version(KIND, plan_to_yaml(plan))
    except Exception as exc:  # the run is paid for; its failure must be recorded, not lost
        _log.exception("writing the query-help plan failed")
        reason = f"error: writing the plan failed: {type(exc).__name__}: {exc}"
        return _failed(store, "error", reason, result)
    store.append(
        "events",
        Event(
            kind=DRAFTED,
            stage=CHECKPOINT,
            by=AGENT_ID,
            data={
                "version": version,
                "databases": chosen,
                "left_out": left_out,
                "revised": saved[0] if saved else None,
                "cost_usd": result.cost_usd,
            },
        ),
    )
    return QueryHelpOutcome(
        ok=True, stop_reason=result.stop_reason, version=version, cost_usd=result.cost_usd
    )


def _failed(store: Store, stop_reason: str, reason: str, result: AgentResult) -> QueryHelpOutcome:
    reason = shorten(reason)
    store.append(
        "events", Event(kind=FAILED, stage=CHECKPOINT, by=AGENT_ID, data={"reason": reason})
    )
    return QueryHelpOutcome(
        ok=False, stop_reason=stop_reason, reason=reason, cost_usd=result.cost_usd
    )


# ---- the person's edits --------------------------------------------------------------------------

EDITED = "query_help.edited"


class QueryHelpConflictError(TransitionError):
    """A save made on a version that is no longer the latest (409): the person's edits would
    overwrite a newer plan."""


def save_query_help(
    flow: ProjectFlow,
    base_version: int,
    by: str,
    *,
    queries: Sequence[tuple[str, str, str | None, bool]] = (),
    remove: Sequence[tuple[str, str]] = (),
    concepts: Sequence[tuple[str, Sequence[str]]] | None = None,
    results: Sequence[tuple[str, str, int | None, date | None]] = (),
) -> tuple[int, QueryPlan]:
    """Save a person's edits of the latest query-help plan as the next version, at once (no
    job, no LLM, nothing checked in a database).

    ``queries`` are ``(database, query, was, add)``: in place of the query ``was`` on that
    database, added beside the database's others with ``add``, and with neither, in place of the
    database's one query (added when it has none), as ``gather.search``'s plan edit reads them.
    A query a person writes is marked as theirs (``by``), so a revision keeps it. ``remove`` names
    queries to take out; ``concepts``, when given, replace the plan's. The picked databases stay.
    ``results`` are ``(database, query, retrieved, searched_on)``: what running that query on the
    database's own site gave, recorded by ``by`` (#1047), after the other edits; a query with a
    result is kept when the agent drafts again. A date needs a count, and may not be in the
    future. Changing a query's text makes it a new search: its recorded result is cleared.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        TransitionError: as :func:`check_writable`, or there is no plan yet.
        QueryHelpConflictError: ``base_version`` is not the latest version.
        QueryPlanError: nothing to change, an unknown database, an empty or overlong query, a
            query to replace or remove that the plan does not have, both ``was`` and ``add``, a
            database with several queries and neither, or a plan the model refuses.
    """
    require_human(by, "edit the queries")
    check_writable(flow)
    saved = latest_help(flow.store)
    if saved is None:
        raise TransitionError("there is no query plan yet; draft one first")
    latest, plan = saved
    if base_version != latest:
        raise QueryHelpConflictError(
            f"the plan was changed since v{base_version}: v{latest} is the latest; start from it"
        )
    if not queries and not remove and concepts is None and not results:
        raise QueryPlanError("no queries to change")
    edited = list(plan.queries)

    def position(database: str, query: str, verb: str) -> int:
        key = query_key(database, query)
        for index, planned in enumerate(edited):
            if query_key(planned.database, planned.query) == key:
                return index
        raise QueryPlanError(f"the plan has no such query on {database} to {verb}")

    for database, query in remove:
        del edited[position(database, query, "remove")]
    unmarked = [database for database, _, was, add in queries if was is None and not add]
    twice = sorted({d for d in unmarked if unmarked.count(d) > 1})
    if twice:  # as gather.search's plan edit refuses it (#972 R1-2)
        raise QueryPlanError(
            f"{', '.join(twice)} named twice without was or add: one query per database "
            "unless marked"
        )
    before = list(edited)  # an unmarked query replaces the database's query as saved
    for database, query, was, add in queries:
        if database not in DATABASES:
            raise QueryPlanError(
                f"unknown database {database!r}; expected one of {', '.join(DATABASES)}"
            )
        if not query.strip():
            raise QueryPlanError(f"the query for {database} is empty")
        if add and was is not None:
            raise QueryPlanError(f"{database}: a query is either added or replaces another")
        if not add and was is None:
            existing = [q.query for q in before if q.database == database]
            if len(existing) > 1:
                raise QueryPlanError(
                    f"{database} has {len(existing)} queries; say which one to replace (was), "
                    "or add one (add)"
                )
            was = existing[0] if existing else None
        if was is None:
            last = max((i for i, q in enumerate(edited) if q.database == database), default=None)
            mine = _persons(database, query, f"Added by {by}.", by)
            edited.insert(len(edited) if last is None else last + 1, mine)
        else:
            index = position(database, was, "replace")
            if query_key(database, query) != query_key(database, was):
                edited[index] = _persons(database, query, f"Edited by {by}.", by)
    for database, query, retrieved, searched_on in results:
        index = position(database, query, "record results for")
        if retrieved is None and searched_on is not None:
            raise QueryPlanError(f"{database}: give the records retrieved with the date")
        if searched_on is not None and searched_on > date.today() + timedelta(days=1):
            raise QueryPlanError(f"{database}: the search date {searched_on} is in the future")
        recorded = retrieved is not None
        try:  # validated, so a count out of range is refused with the reason
            edited[index] = PlannedQuery.model_validate(
                {
                    **edited[index].model_dump(),
                    "retrieved": retrieved,
                    "searched_on": searched_on,
                    "recorded_by": by if recorded else None,
                }
            )
        except ValidationError as exc:
            raise QueryPlanError(f"{database}: {_problem(exc)}") from exc
    if not edited:
        raise QueryPlanError("a plan needs at least one query; add one before removing the last")
    update: dict[str, Any] = {"queries": edited, "by": by}
    if concepts is not None:
        update["concepts"] = [{"name": name, "terms": list(terms)} for name, terms in concepts]
    try:
        new = QueryPlan.model_validate({**plan.model_dump(), **update})
    except ValidationError as exc:
        raise QueryPlanError(_problem(exc)) from exc
    version = flow.store.write_version(KIND, plan_to_yaml(new))
    flow.store.append(
        "events",
        Event(kind=EDITED, stage=CHECKPOINT, by=by, data={"version": version, "from": latest}),
    )
    return version, new


def _persons(database: str, query: str, rationale: str, by: str) -> PlannedQuery:
    try:
        return PlannedQuery(database=database, query=query, rationale=rationale, by=by)
    except ValidationError as exc:
        raise QueryPlanError(f"the query for {database}: {_problem(exc)}") from exc


def _problem(exc: ValidationError) -> str:
    problem = exc.errors()[0]
    where = ".".join(str(p) for p in problem["loc"])
    message = str(problem["msg"]).removeprefix("Value error, ")
    return f"{where}: {message}" if where else message
