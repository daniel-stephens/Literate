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
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from literate.connectors.base import FACTORIES, ConnectorUnavailableError
from literate.core.flow import (
    ProjectFlow,
    full_runs,
    plan_runs,
    preview_merge,
    queries_approval,
    require_searching,
)
from literate.core.machine import TransitionError, require_human
from literate.core.models import Event, PaperRecord, SearchRun
from literate.core.queryplan import (
    MAX_QUERY,
    QUERY_AGENT_OUTPUT_SCHEMA,
    Concept,
    PilotCheck,
    PlannedQuery,
    QueryPlan,
    QueryPlanError,
    found_seeds,
    keep_own_queries,
    own_queries,
    plan_from_output,
    plan_from_yaml,
    plan_to_yaml,
    query_key,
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
   and the inclusion criteria, name the core concepts the search must combine: the two or three
   ideas that every relevant paper has to mention in its title or abstract, usually what is
   studied and what is done to it or measured about it. A research question may need a term the
   review question alone does not suggest.
   - Every concept is ANDed with the others, so each extra one loses relevant papers. Do not make
     a concept of something a relevant paper may leave unsaid: its study design or validation
     ("empirical study"), its setting or context, its data sets, the variables or outcomes it
     reports, or its dates. Do not make one of the general field either ("software",
     "software projects", "patients"): the other concepts' terms already place a paper in it. The
     person screens for all of those; use the database's own date filter for a period.
   - When one concept joins two ideas, make it two concepts: "fault prediction" as a phrase misses
     "predicting fault-proneness" and "defect predictors", while (fault* OR defect* OR bug*) AND
     (predict*) finds them. Keep each concept to ways of saying that one idea: terms for two
     ideas in one OR list match every paper that mentions either.
   - Then list keywords for each concept, generously: synonyms, spelling variants, related terms
     and every word form. Use single words, not phrases, wherever a single word carries the idea,
     and write a word with several endings once as a stem with a trailing * (predict* for
     predict, prediction, predicting, predictor). Do not qualify a word with one the field
     already implies: "software metric*" misses "object-oriented metrics", "design measures" and
     "code churn", where metric* OR measure* OR churn finds them. Keep a phrase only when its
     words mean something else apart. The concepts' `terms` are the plan's keywords, which the
     person reads and edits: always write them with stems, whatever the databases.
2. Write one query for every database listed as available, in that database's own syntax: OR the
   terms within a concept, AND the concepts together, and use its field tags where they help (for
   example arXiv `all:` / `ti:` / `abs:`, PubMed `[tiab]` and MeSH terms, Scopus
   `TITLE-ABS-KEY(...)`). A query follows its own database: keep the stems' * in every database
   the list below says takes one. Only in a database that takes none, replace each stem in that
   one query with its two or three commonest forms (predict OR prediction OR predicting), not
   every form; there a * is refused or read as a letter. Do the same for a stem shorter than a
   database's least length (PubMed wants four letters before the *: bug OR bugs, not bug*).
   Where the list says a database reads plain words, give that query as words alone, with no
   AND, OR or brackets: they would be read as words to match.
   A query may be at most {max_query} characters, and a longer one is sent back: when one would
   pass that, leave out its least useful terms; do not abbreviate words or drop a concept.
   A systematic search must not miss relevant papers: when in doubt, prefer the query that finds
   too much, since screening removes the rest. Give a short rationale for each query; the person
   edits them before approving.
3. Use search_database to try a query and see its total hit count and first hits. Revise a query
   that misses the seed papers listed below or finds too little; narrow one only when it finds
   far more than a person could screen, and then by tightening a concept's terms, not by adding a
   concept.
4. Name the perspectives your queries leave out, in `perspectives`, so the person can decide
   whether the search should cover them. Look for three kinds: another field that studies the same
   thing under its own terms (`field`), other words for a concept that your queries do not use
   (`synonyms`), and work that takes an opposing or critical view and may not use the review's
   framing (`opposing`); use `other` for anything else. For each give a name, why papers from it
   could matter to this review, and terms that would find them. Name only real gaps in your own
   queries; if you find none, leave the list empty and say so in the notes.

If notes from the reviewer are present, the previous plan was sent back: address every note.
Submit the plan with submit_output.""".replace("{max_query}", str(MAX_QUERY))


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
        output_rules=plan_rules([name for name, why in availability.items() if why is None]),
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
        drafted = plan_from_output(result.output, protocol_version)
        draft = keep_own_queries(drafted, _latest(store))
    except QueryPlanError as exc:
        return _fail(flow, "invalid_output", f"invalid_output: {exc}", result)
    kept = {query_key(q.database, q.query) for q in draft.queries}
    left_out = sorted(
        {q.database for q in drafted.queries if query_key(q.database, q.query) not in kept}
    )
    note = ""
    if left_out:  # the person's own queries fill these databases: said, so it is not a surprise
        note = f"; the agent's query on {', '.join(left_out)} was left out (your own fill it)"
        _log.info("left out the agent's query on %s: the person's fill it", ", ".join(left_out))
    try:
        plan = check_plan(store, draft, seeds, connectors)
        version = store.write_version("query_plan", plan_to_yaml(plan))
        flow.submit(CHECKPOINT, summary=_summary(plan, version) + note, by=AGENT_ID)
    except Exception as exc:  # the run is paid for; its failure must be recorded, not lost
        _log.exception("checking or writing the query plan failed")
        reason = shorten(f"error: checking or writing the plan failed: {type(exc).__name__}: {exc}")
        return _fail(flow, "error", reason, result)
    return SearchOutcome(
        ok=True, stop_reason=result.stop_reason, plan_version=version, cost_usd=result.cost_usd
    )


TRUNCATION: dict[str, str] = {
    "arxiv": "takes a trailing * (predict*)",
    "pubmed": "takes a trailing * after four letters or more (pred*, not bug*)",
    "ieee": "takes a trailing * after three letters or more",
    "scopus": "takes a trailing * (predict*)",
    "acm": "takes a trailing * (predict*)",
    "openalex": "no *: a query with one is refused. It stems plurals itself; write the other "
    "word forms in full (predict OR prediction OR predicting)",
    "semantic_scholar": "no *, and no AND, OR or brackets: the query is plain words, ranked by "
    "relevance. Give the few words that best name the topic (fault defect prediction "
    "predicting), and write a hyphenated word with a space, since a hyphen finds nothing",
    "crossref": "no *, and no AND, OR or brackets: the query is plain words, ranked by "
    "relevance, and a work has to match at least a fifth of them. Give the few words that best "
    "name the topic (fault defect prediction predicting)",
}
"""Whether each database's search takes a trailing ``*`` (#678), as the agent is told with the
list of databases. OpenAlex's ``search=`` refuses a wildcard; Semantic Scholar's relevance search
and Crossref's ``query=`` read free text, where ``predict*`` is a literal token."""
NO_TRUNCATION = tuple(name for name, note in TRUNCATION.items() if note.startswith("no *"))
"""The databases whose queries may not hold a ``*``; :func:`truncation_rules` refuses one."""
PLAIN_WORDS = ("semantic_scholar", "crossref")
"""The databases whose search reads no operators (#704): Semantic Scholar's relevance search
("No special query syntax is supported", its API reference) and Crossref's ``query=``, which has
no boolean operators and ranks by how many of the words match (Crossref's support forum). A
query for one may hold no ``AND``, ``OR``, ``NOT`` or bracket; :func:`plain_word_rules` refuses
those, since they would be read as words to match."""
OPERATORS = r"\b(?:AND|OR|NOT)\b|[()]"
"""An operator or bracket, which a :data:`PLAIN_WORDS` database reads as words to match."""


def truncation_rules(databases: Sequence[str]) -> list[dict[str, Any]]:
    """Output rules, one per database of ``databases`` that takes no ``*``: a query for it that
    holds one is rejected with the reason, and the agent corrects it."""
    return [
        {
            "if": {"properties": {"database": {"const": name}}, "required": ["database"]},
            "then": {
                "not": {
                    "$comment": f"the query for {name} holds a *, which {name} does not take: "
                    + (
                        "give plain words there, with no AND, OR or brackets"
                        if name in PLAIN_WORDS
                        else "write the word forms in full there"
                    ),
                    "properties": {"query": {"pattern": r"\*"}},
                    "required": ["query"],
                }
            },
        }
        for name in databases
        if name in NO_TRUNCATION
    ]


def repeat_rules() -> list[dict[str, Any]]:
    """Output rules that the plan has at most one query per database (#595): a second one is
    sent back with the reason while the agent can still correct it. Only a person adds more."""
    return [
        {
            "not": {
                "$comment": f"has more than one query for {name}; give one query per database",
                "contains": {
                    "properties": {"database": {"const": name}},
                    "required": ["database"],
                },
                "minContains": 2,
            }
        }
        for name in FACTORIES
    ]


def plain_word_rules(databases: Sequence[str]) -> list[dict[str, Any]]:
    """Output rules, one per database of ``databases`` that reads plain words only: a query for
    it that holds ``AND``, ``OR``, ``NOT`` (in capitals) or a bracket is rejected with the
    reason, and the agent corrects it."""
    return [
        {
            "if": {"properties": {"database": {"const": name}}, "required": ["database"]},
            "then": {
                "not": {
                    "$comment": f"the query for {name} holds AND, OR, NOT or a bracket, which "
                    f"{name} does not read as operators: give plain words there",
                    "properties": {"query": {"pattern": OPERATORS}},
                    "required": ["query"],
                }
            },
        }
        for name in databases
        if name in PLAIN_WORDS
    ]


def plan_rules(databases: Sequence[str]) -> dict[str, Any]:
    """The agent's output rules for a plan over the available ``databases``: a query for each
    (:func:`coverage_rules`), at most one on any database (:func:`repeat_rules`), no ``*`` where
    the database takes none (:func:`truncation_rules`) and no operators where it reads plain
    words (:func:`plain_word_rules`)."""
    rules = coverage_rules(databases) or {"properties": {"queries": {"allOf": []}}}
    rules["properties"]["queries"]["allOf"] += repeat_rules()  # whatever is available (#595)
    per_query = [*truncation_rules(databases), *plain_word_rules(databases)]
    if per_query:
        rules["properties"]["queries"]["items"] = {"allOf": per_query}
    return rules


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


class QueryChange(BaseModel):
    """One query a person puts into the plan: in place of the query ``was`` on that database, or
    as a new one (``was`` is ``None``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    database: str
    query: str
    was: str | None = None


class QueryRef(BaseModel):
    """A query of the plan, named by its database and text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    database: str
    query: str


class PlanChanges(BaseModel):
    """A person's edit of the query plan (H13-1b): queries replaced or added, queries removed,
    and, when given, the whole list of concepts with their keywords."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    queries: tuple[QueryChange, ...] = ()
    remove: tuple[QueryRef, ...] = ()
    concepts: tuple[Concept, ...] | None = None

    @property
    def touches_queries(self) -> bool:
        """Whether a query is replaced, added or removed (then the plan is checked again)."""
        return bool(self.queries or self.remove)


def changes_from_mapping(plan: QueryPlan, queries: Mapping[str, str]) -> PlanChanges:
    """The edit a ``database -> query`` mapping stands for (the form from before H13-1b): the
    database's one query is replaced, or the query is added when the database has none.

    Raises:
        QueryPlanError: the database has several queries, so the mapping does not say which.
    """
    changes = []
    for name, query in queries.items():
        existing = [q.query for q in plan.queries if q.database == name]
        if len(existing) > 1:
            raise QueryPlanError(
                f"{name} has {len(existing)} queries; say which one to replace (was), or add one"
            )
        changes.append(
            QueryChange(database=name, query=query, was=existing[0] if existing else None)
        )
    return PlanChanges(queries=tuple(changes))


def prepare_plan_edit(
    flow: ProjectFlow, edit: PlanChanges | Mapping[str, str], by: str
) -> QueryPlan:
    """The latest plan with the person's ``edit`` put in, not yet checked.

    A replaced query takes the place of the one it names (its rationale becomes "Edited by
    ``by``."); an added one goes after its database's last query ("Added by ``by``."); removed
    ones go. Other queries stay as they are, with their checks. ``concepts``, when given, replace
    the plan's. A ``database -> query`` mapping is read by :func:`changes_from_mapping`. Writes
    nothing, so a refusal leaves the project untouched.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        TransitionError: searching is switched off, ``gather.search`` is not awaiting review, it
            has no readable plan, or the latest plan's queries are already approved (their results
            await review).
        QueryPlanError: nothing to change, an unknown database, an empty or overlong query, a
            query to replace or remove that the plan does not have, the same query twice on a
            database, too many on one, or no query left.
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
    plan = plan_from_yaml(text)
    if not isinstance(edit, PlanChanges):
        if not edit:
            raise QueryPlanError("no queries to change")
        _known(edit.items())
        edit = changes_from_mapping(plan, edit)
    if not edit.touches_queries and edit.concepts is None:
        raise QueryPlanError("no queries to change")
    _known((c.database, c.query) for c in edit.queries)  # every change, not one per database
    queries = list(plan.queries)

    def position(database: str, query: str, verb: str) -> int:
        key = query_key(database, query)
        for index, planned in enumerate(queries):
            if query_key(planned.database, planned.query) == key:
                return index
        raise QueryPlanError(f"the plan has no such query on {database} to {verb}")

    for gone in edit.remove:
        del queries[position(gone.database, gone.query, "remove")]
    for change in edit.queries:
        if change.was is None:
            added = _planned(change.database, change.query, f"Added by {by}.", by)
            last = max(
                (i for i, q in enumerate(queries) if q.database == change.database), default=None
            )
            queries.insert(len(queries) if last is None else last + 1, added)
            continue
        index = position(change.database, change.was, "replace")
        if query_key(change.database, change.query) != query_key(change.database, change.was):
            queries[index] = _planned(change.database, change.query, f"Edited by {by}.", by)
    if not queries:
        raise QueryPlanError("a plan needs at least one query; add one before removing the last")
    update: dict[str, Any] = {"queries": queries}
    if edit.concepts is not None:
        update["concepts"] = edit.concepts
    try:
        return QueryPlan(**{**plan.model_dump(), **update})
    except ValidationError as exc:
        raise _plan_error(exc) from exc


def _plan_error(exc: ValidationError, about: str = "") -> QueryPlanError:
    problem = exc.errors()[0]
    where = ".".join(str(p) for p in problem["loc"])
    message = str(problem["msg"]).removeprefix("Value error, ")
    return QueryPlanError(f"{about}{where}: {message}" if where else f"{about}{message}")


def _planned(database: str, query: str, rationale: str, by: str) -> PlannedQuery:
    """A person's query for the plan, marked as ``by``'s; an overlong one is a
    :class:`QueryPlanError`."""
    try:
        return PlannedQuery(database=database, query=query, rationale=rationale, by=by)
    except ValidationError as exc:
        raise _plan_error(exc, f"the query for {database}: ") from exc


def edit_counts(before: QueryPlan, edit: PlanChanges) -> dict[str, Any]:
    """What a person's ``edit`` of the plan ``before`` did, for the ``query_plan.edited`` event,
    counted from the edit itself: a query replacing another with a different text is ``edited``,
    one without ``was`` is ``added``, one in ``remove`` is ``removed``; ``databases`` are those
    of these queries. (Counting from the plans before and after would call an unrelated removal
    and addition one edit.)"""
    edited = [
        c
        for c in edit.queries
        if c.was is not None and query_key(c.database, c.query) != query_key(c.database, c.was)
    ]
    added = [c for c in edit.queries if c.was is None]
    touched = [c.database for c in (*edited, *added)] + [r.database for r in edit.remove]
    return {
        "databases": sorted(set(touched)),
        "edited": len(edited),
        "added": len(added),
        "removed": len(edit.remove),
        "concepts": edit.concepts is not None and edit.concepts != before.concepts,
        "checked": bool(touched),
    }


def _known(queries: Iterable[tuple[str, str]]) -> None:
    for name, query in queries:
        if name not in FACTORIES:
            raise QueryPlanError(
                f"unknown database {name!r}; expected one of {', '.join(FACTORIES)}"
            )
        if not query.strip():
            raise QueryPlanError(f"the query for {name} is empty")


def edit_query_plan(
    flow: ProjectFlow,
    edit: PlanChanges | Mapping[str, str],
    by: str,
    *,
    provider: ConnectorProvider | None = None,
) -> int:
    """Put the person's ``edit`` into the plan, check it again and store the new version.

    When a query was replaced, added or removed, every query is run once again (the pilot runs
    are recorded as ``by``); an edit of the concepts alone runs nothing and the checks stand. No
    LLM is called. The checkpoint stays awaiting review: the person approves the queries
    afterwards, as with the agent's plan.

    Returns:
        The new plan version.

    Raises:
        As :func:`prepare_plan_edit`; nothing is written then.
    """
    store = flow.store
    plan = prepare_plan_edit(flow, edit, by)  # refuses when there is no plan
    previous = store.list_versions("query_plan")[-1]
    before = plan_from_yaml(store.read_version("query_plan", previous))
    if not isinstance(edit, PlanChanges):
        edit = changes_from_mapping(before, edit)
    counts = edit_counts(before, edit)
    if counts["checked"]:
        seeds = [store.read_paper(paper_id) for paper_id in store.list_papers()]
        plan = check_plan(store, plan, seeds, provider or review_connectors(store), by=by)
    version = store.write_version("query_plan", plan_to_yaml(plan))
    store.append(
        "events",
        Event(
            kind=PLAN_EDITED,
            stage=CHECKPOINT,
            by=by,
            data={"version": version, "from": previous, **counts},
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
    if ready:
        notes = [f"- {name}: {TRUNCATION[name]}" for name in ready if name in TRUNCATION]
        parts.append("Truncation in each:\n" + "\n".join(notes))
    parts.append(f"Each query: at most {MAX_QUERY} characters.")  # whatever is available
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
        own = _own_queries(text)
        if own:
            parts.append(
                "The person added or edited these queries themselves:\n"
                + "\n".join(f"- {database}: {query}" for database, query in own)
                + "\nThey are kept in the new plan as they are; do not repeat them. Submit your "
                "own one query per database, as always, beside them."
            )
    return "\n\n".join(parts)


def _latest(store: Store) -> QueryPlan | None:
    """The latest stored plan; ``None`` when there is none or it cannot be read."""
    latest = store.read_latest("query_plan")
    if latest is None:
        return None
    try:
        return plan_from_yaml(latest[1])
    except QueryPlanError as exc:  # said, not hidden: the person's own queries cannot be kept
        _log.warning("plan v%s cannot be read, so no query is carried over: %s", latest[0], exc)
        return None


def _own_queries(text: str) -> list[tuple[str, str]]:
    """The queries of a stored plan that a person added or edited, for the agent's message; none
    when the plan cannot be read."""
    try:
        plan = plan_from_yaml(text)
    except QueryPlanError:
        return []
    return [(q.database, q.query) for q in own_queries(plan)]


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
        # a run belongs to the query with its database and text (several per database, H13-1b)
        done = {
            query_key(run.database, run.query)
            for run in full_runs(store, version)
            if run.status != "failed"
        }
        for planned in plan.queries:
            if query_key(planned.database, planned.query) in done:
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
        runs = tuple(plan_runs(store, version))  # the newest run of each query, in plan order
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
