"""The search-strategy appendix: how the papers were found, from the search log (H4-7).

A scoping review reports its information sources and full search strategy (PRISMA-ScR items 7 and
8; PRISMA-S) so a reader can repeat the search. Nothing here is typed by a person or a model:

- each plan whose results were merged into the library (the first ``papers.merged`` of a
  ``plan_version``, as :func:`~literate.core.prisma.identification` counts them) comes from its
  ``plan.vNNN.yaml`` and the newest full run of each query (:func:`~literate.core.flow.plan_runs`);
  a planned query with no run is reported as not run, never left out;
- each merged snowball round comes from its draft and its lookup runs;
- the upload and deduplication counts are :func:`~literate.core.prisma.identification`'s, so they
  match ``prisma.json``.

:func:`search_strategy_md` is the appendix for the paper; :func:`search_strategy_csv` is one row per
database search, per citation source and direction, and for uploads.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.flow import PAPERS_MERGED, QUERIES_APPROVED, SEARCH_CHECKPOINT, plan_runs
from literate.core.models import Event, SearchRun
from literate.core.prisma import Identification, identification
from literate.core.queryplan import QueryPlanError, plan_from_yaml
from literate.core.snowball import draft_from_yaml
from literate.core.store import ProjectStore, UnknownRecordError
from literate.export.tables import table

STRATEGY_MD = "search_strategy.md"
STRATEGY_CSV = "search_strategy.csv"
STRATEGY_COLUMNS = (
    "source",
    "version",
    "protocol_version",
    "database",
    "query",
    "searched_at",
    "status",
    "reason",
    "records",
    "database_total",
    "limit",
    "run_id",
    "approved_by",
)
NOT_RUN = "not run"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class DatabaseSearch(_Frozen):
    """One planned query and how its newest full run ended."""

    database: str
    query: str
    status: str
    """``ok``, ``failed``, ``skipped`` or :data:`NOT_RUN`."""
    reason: str | None = None
    run_id: str | None = None
    time: datetime | None = None
    records: int | None = None
    """Records retrieved (``None`` when not run)."""
    total: int | None = None
    """The database's own hit count for the query, when it gave one."""
    limit: int | None = None
    """The most records the run asked for, when the run recorded it."""


class PlanSearch(_Frozen):
    """A query plan version whose results were merged into the library."""

    plan_version: int
    protocol_version: int
    queries_approved_by: str | None
    results_approved_by: str | None
    concepts: tuple[tuple[str, tuple[str, ...]], ...]
    seeds: int
    recall: float | None
    missed_seeds: tuple[str, ...]
    searches: tuple[DatabaseSearch, ...]
    plan_missing: str | None = None
    """Why the plan file could not be read; the searches then come from its recorded runs alone."""


class CitationLookups(_Frozen):
    """The lookups of one citation source in one direction within a snowball round."""

    database: str
    direction: str
    """``references`` (backward) or ``citations`` (forward)."""
    ok: int
    failed: int
    skipped: int
    records: int
    first: datetime | None
    limits: tuple[int, ...]


class CitationSearch(_Frozen):
    """A snowball round whose selection was merged into the library."""

    snowball_version: int
    protocol_version: int
    approved_by: str | None
    seed_papers: int
    lookups: tuple[CitationLookups, ...]
    problems: tuple[str, ...]
    candidates: int
    selected: int
    added: int


class SearchStrategy(_Frozen):
    """Everything the appendix reports."""

    plans: tuple[PlanSearch, ...]
    citation_searches: tuple[CitationSearch, ...]
    identification: Identification


def search_strategy(store: ProjectStore) -> SearchStrategy:
    """The search strategy of ``store``'s review, read from its search log."""
    events = store.read("events")
    plans: list[PlanSearch] = []
    rounds: list[CitationSearch] = []
    for merge in _first_merges(events):
        if "plan_version" in merge.data:
            plans.append(_plan(store, events, merge))
        else:
            rounds.append(_round(store, merge))
    return SearchStrategy(
        plans=tuple(plans), citation_searches=tuple(rounds), identification=identification(store)
    )


def _first_merges(events: Iterable[Event]) -> list[Event]:
    seen: set[tuple[str, int]] = set()
    first = []
    for event in events:
        if event.kind != PAPERS_MERGED:
            continue
        key = "plan_version" if "plan_version" in event.data else "snowball_version"
        if key not in event.data:
            continue  # identification() refuses such an event; the counts below would fail first
        marker = (key, int(event.data[key]))
        if marker not in seen:
            seen.add(marker)
            first.append(event)
    return first


def _plan(store: ProjectStore, events: list[Event], merge: Event) -> PlanSearch:
    version = int(merge.data["plan_version"])
    runs = {run.database: run for run in plan_runs(store, version)}
    approvers = [
        e.by
        for e in events
        if e.kind == "stage.reopen"
        and e.stage == SEARCH_CHECKPOINT
        and e.data.get(QUERIES_APPROVED) == version
    ]
    queries_by = approvers[-1] if approvers else None
    try:
        plan = plan_from_yaml(store.read_version("query_plan", version))
    except (UnknownRecordError, QueryPlanError) as exc:
        # the runs still say what was searched; the plan's concepts and seed check are lost
        first = next(iter(runs.values()), None)
        return PlanSearch(
            plan_version=version,
            protocol_version=first.protocol_version if first else 0,
            queries_approved_by=queries_by,
            results_approved_by=merge.by,
            concepts=(),
            seeds=0,
            recall=None,
            missed_seeds=(),
            searches=tuple(_database_search(db, run.query, run) for db, run in runs.items()),
            plan_missing=str(exc),
        )
    searches = tuple(
        _database_search(q.database, q.query, runs.get(q.database)) for q in plan.queries
    )
    return PlanSearch(
        plan_version=version,
        protocol_version=plan.protocol_version,
        queries_approved_by=queries_by,
        results_approved_by=merge.by,
        concepts=tuple((c.name, tuple(c.terms)) for c in plan.concepts),
        seeds=len(plan.seeds),
        recall=plan.recall,
        missed_seeds=tuple(plan.missed_seeds),
        searches=searches,
    )


def _database_search(database: str, query: str, run: SearchRun | None) -> DatabaseSearch:
    if run is None:
        return DatabaseSearch(
            database=database,
            query=query,
            status=NOT_RUN,
            reason="no run of this query was recorded",
        )
    return DatabaseSearch(
        database=database,
        query=run.query,
        status=run.status,
        reason=run.reason,
        run_id=run.run_id,
        time=run.time,
        records=len(run.records),
        total=run.total,
        limit=run.limit,
    )


def _round(store: ProjectStore, merge: Event) -> CitationSearch:
    version = int(merge.data["snowball_version"])
    draft = draft_from_yaml(store.read_version("snowball", version))
    runs = [store.read_search_run(run_id) for run_id in draft.lookups]
    groups: dict[tuple[str, str], list[SearchRun]] = {}
    for run in runs:
        groups.setdefault((run.database, run.kind), []).append(run)
    lookups = tuple(
        CitationLookups(
            database=database,
            direction=direction,
            ok=sum(r.status == "ok" for r in group),
            failed=sum(r.status == "failed" for r in group),
            skipped=sum(r.status == "skipped" for r in group),
            records=sum(len(r.records) for r in group),
            first=min(r.time for r in group),
            limits=tuple(sorted({r.limit for r in group if r.limit is not None})),
        )
        for (database, direction), group in sorted(groups.items())
    )
    return CitationSearch(
        snowball_version=version,
        protocol_version=draft.protocol_version,
        approved_by=merge.by,
        seed_papers=len({r.seed_paper for r in runs if r.seed_paper}),
        lookups=lookups,
        problems=tuple(draft.lookup_problems),
        candidates=len(draft.candidates),
        selected=len(draft.selected),
        added=int(merge.data.get("added", 0)),
    )


# ---- Markdown ------------------------------------------------------------------------------------


def search_strategy_md(strategy: SearchStrategy) -> str:
    """The appendix as Markdown, for the paper."""
    out = [
        "# Search strategy",
        "",
        "Written from the project's search log (`searches/` and `events.jsonl`); nothing in it "
        "was typed in. Times are UTC.",
        "",
        "## Database searches",
        "",
    ]
    if not strategy.plans:
        out += [
            "No database search was run: no query plan's results were added to the library.",
            "",
        ]
    for plan in strategy.plans:
        out += _plan_md(plan)
    out += ["## Citation searching", ""]
    if not strategy.citation_searches:
        out += ["No citation searching (snowballing) was added to the library.", ""]
    for found in strategy.citation_searches:
        out += _round_md(found)
    ident = strategy.identification
    out += [
        "## Other sources",
        "",
        f"Papers uploaded by hand: {ident.records_from_uploads}.",
        "",
        "## Deduplication",
        "",
        "| Records | n |",
        "|---|---|",
        f"| Retrieved from databases | {ident.records_from_databases} |",
        f"| Uploaded by hand | {ident.records_from_uploads} |",
        f"| Duplicates removed | {ident.duplicates_removed} |",
        f"| Left after duplicates were removed | {ident.records_after_duplicates_removed} |",
        f"| Added by citation searching | {ident.records_from_citation_searching} |",
        "",
        "The same counts as `prisma.json`.",
        "",
        "## Limits of the search",
        "",
        "- No date, language or publication-type filter is applied by the tool; any such limit "
        "is part of the query text shown above.",
        "- Each query retrieves at most its limit; the database total shows how many records "
        "matched. A limit shown as not recorded comes from a run made before limits were logged.",
        "- Citation searching is one round: the references and citations of the papers in the "
        "library at the time, not of the papers it added.",
        "",
    ]
    return "\n".join(out)


def _plan_md(plan: PlanSearch) -> list[str]:
    out = [f"### Query plan v{plan.plan_version} (protocol v{plan.protocol_version})", ""]
    out.append(
        f"Queries approved by {plan.queries_approved_by or 'not recorded'}; "
        f"results approved by {plan.results_approved_by or 'not recorded'}."
    )
    out.append("")
    if plan.plan_missing:
        out += [
            f"The plan file could not be read ({plan.plan_missing}), so its concepts and seed "
            "check are not shown; the searches below come from the recorded runs.",
            "",
        ]
    if plan.concepts:
        out.append("Concepts:")
        out += [f"- {name}: {'; '.join(terms)}" for name, terms in plan.concepts]
        out.append("")
    if plan.seeds:
        found = f"recall {round(plan.recall * 100)}%" if plan.recall is not None else "not checked"
        missed = f"; missed: {', '.join(plan.missed_seeds)}" if plan.missed_seeds else ""
        out += [f"Seed check: {plan.seeds} known papers, {found}{missed}.", ""]
    for search in plan.searches:
        out += _search_md(search)
    return out


def _search_md(search: DatabaseSearch) -> list[str]:
    head = f"#### {search.database}"
    if search.status == NOT_RUN:
        facts = f"Not run: {search.reason}."
    else:
        when = _when(search.time)
        if search.status == "ok":
            total = f" of {search.total} reported" if search.total is not None else ""
            facts = f"Searched {when}: {search.records} records retrieved{total}"
        else:
            facts = f"{search.status.capitalize()} {when}: {search.reason or 'no reason recorded'}"
        facts += f"; limit {search.limit if search.limit is not None else 'not recorded'}"
        facts += f"; run `{search.run_id}`."
    fence = _fence(search.query)
    return [head, "", facts, "", f"{fence}text", search.query, fence, ""]


def _fence(text: str) -> str:
    """A code fence longer than any run of backticks in ``text``, so the query cannot close it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _round_md(found: CitationSearch) -> list[str]:
    out = [
        f"### Snowball v{found.snowball_version} (protocol v{found.protocol_version})",
        "",
        f"Looked up from {found.seed_papers} library papers; selection approved by "
        f"{found.approved_by or 'not recorded'}.",
        "",
        "| Source | Direction | Lookups ok | Failed | Skipped | Records | Limit | First run |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for lk in found.lookups:
        limit = ", ".join(str(n) for n in lk.limits) or "not recorded"
        out.append(
            f"| {lk.database} | {lk.direction} | {lk.ok} | {lk.failed} | {lk.skipped} | "
            f"{lk.records} | {limit} | {_when(lk.first)} |"
        )
    out.append("")
    if found.problems:
        out += ["Lookup problems:", *[f"- {p}" for p in found.problems], ""]
    out += [
        f"Candidates found (not yet in the library): {found.candidates}; selected: "
        f"{found.selected}; added after removing duplicates: {found.added}.",
        "",
    ]
    return out


def _when(time: datetime | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M") if time is not None else "at a time not recorded"


# ---- CSV -----------------------------------------------------------------------------------------


def search_strategy_csv(strategy: SearchStrategy) -> str:
    """One row per database search, per citation source and direction, and one for uploads."""
    rows: list[list[str]] = []
    for plan in strategy.plans:
        for s in plan.searches:
            rows.append(
                [
                    "database",
                    str(plan.plan_version),
                    str(plan.protocol_version),
                    s.database,
                    s.query,
                    _iso(s.time),
                    s.status,
                    s.reason or "",
                    _num(s.records),
                    _num(s.total),
                    _num(s.limit),
                    s.run_id or "",
                    plan.queries_approved_by or "",
                ]
            )
    for found in strategy.citation_searches:
        for lk in found.lookups:
            rows.append(
                [
                    lk.direction,
                    str(found.snowball_version),
                    str(found.protocol_version),
                    lk.database,
                    "",
                    _iso(lk.first),
                    f"ok {lk.ok}; failed {lk.failed}; skipped {lk.skipped}",
                    "",
                    str(lk.records),
                    "",
                    ", ".join(str(n) for n in lk.limits),
                    "",
                    found.approved_by or "",
                ]
            )
    ident = strategy.identification
    rows.append(
        ["upload", "", "", "", "", "", "ok", "", str(ident.records_from_uploads), "", "", "", ""]
    )
    return table(STRATEGY_COLUMNS, rows)


def _iso(time: datetime | None) -> str:
    return time.isoformat() if time is not None else ""


def _num(value: int | None) -> str:
    return "" if value is None else str(value)


def export_strategy(store: ProjectStore) -> list[str]:
    """Write both files under ``reports/``; returns their names."""
    strategy = search_strategy(store)
    store.write_report_artifact(STRATEGY_MD, search_strategy_md(strategy))
    store.write_report_artifact(STRATEGY_CSV, search_strategy_csv(strategy))
    return [STRATEGY_MD, STRATEGY_CSV]
