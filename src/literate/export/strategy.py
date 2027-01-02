"""The search-strategy appendix: how the papers were found, from the search log (H4-7).

A scoping review reports its information sources and full search strategy (PRISMA-ScR items 7 and
8; PRISMA-S) so a reader can repeat the search. Nothing here is written by a model, and only the
searches a person ran on a database's own site carry what they typed (the records retrieved and
the date):

- each plan whose results were merged into the library (the first ``papers.merged`` of a
  ``plan_version``, as :func:`~literate.core.prisma.identification` counts them) comes from its
  ``plan.vNNN.yaml`` and the newest full run of each query (:func:`~literate.core.flow.plan_runs`);
  a planned query with no run is reported as not run, never left out;
- each merged snowball round comes from its draft and its lookup runs;
- each imported database export (H8-2) comes from its import run: source, platform, source type,
  query, date of search, limits, filters, file and SHA-256, and hits, as PRISMA-S items 1-3, 8, 9
  and 13 ask (Rethlefsen et al., Syst Rev 2021;10:39);
- each search the person ran on a database's own site with a query-help query, with the records it
  retrieved and the date, as they recorded them (#1047,
  :func:`~literate.core.recorded.recorded_searches`);
- the upload and deduplication counts are
  :func:`~literate.core.prisma.reported_identification`'s, so they match ``prisma.json`` in a
  review with the PRISMA 2020 flow too (H9-2).

:func:`search_strategy_md` is the appendix for the paper; :func:`search_strategy_csv` has its
searches by row: one per database search, one per plan whose file is missing, one per
snowball round (papers added, and why its draft or runs could not be read), one per citation source
and direction, one per imported export, one per recorded search (``recorded``), and one for
uploads. Only the Markdown has the concepts,
the seed check, the results approver, the seed-paper, candidate, shown and selected counts, the
deduplication counts and the limits of the search.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from literate.core.flow import (
    PAPERS_FAILED,
    PAPERS_MERGED,
    QUERIES_APPROVED,
    SEARCH_CHECKPOINT,
    SNOWBALL_CHECKPOINT,
    full_runs,
    plan_runs,
)
from literate.core.gaps import (
    GAP_KINDS,
    DecidedGap,
    Gap,
    GapError,
    gap_decisions,
    latest_analysis,
)
from literate.core.models import Event, SearchRun
from literate.core.prisma import IMPORT_RUN, Identification, reported_identification
from literate.core.queryplan import (
    PERSPECTIVE_KINDS,
    Perspective,
    plan_from_yaml,
    query_key,
)
from literate.core.recorded import RecordedSearch, recorded_searches
from literate.core.snowball import SnowballError, draft_from_yaml
from literate.core.store import CorruptProjectError, UnknownRecordError
from literate.core.store_api import Store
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
    "platform",
    "limits",
    "filters",
    "source_type",
    "file",
    "file_sha256",
)
"""The CSV's columns. ``source`` is ``database``, ``plan`` (a plan whose file is missing),
``snowball`` (a round: papers added in ``records``), ``references`` or ``citations`` (citation
searching), ``import`` (an imported database export), ``recorded`` (a query the person ran on the
database's site, with the records retrieved they recorded, #1047; ``approved_by`` is who recorded
it) or ``upload``; ``version`` is the plan's or the
snowball round's. ``approved_by`` is who approved the queries on ``plan`` and ``database`` rows, who
approved the selection on ``snowball``, ``references`` and ``citations`` rows, and who imported the
file on ``import`` rows. The last six columns are filled on ``import`` rows only; there
``searched_at`` is the date the person ran the search and ``records`` the records in the file."""
NOT_RUN = "not run"
INGEST_ATTACHED = "ingest.attached"
"""``literate.ingest.ingest.INGEST_ATTACHED``: an upload that became an imported record's text."""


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
    protocol_version: int | None
    """``None`` when neither the plan file nor any of its runs is left."""
    queries_approved_by: str | None
    results_approved_by: str | None
    concepts: tuple[tuple[str, tuple[str, ...]], ...]
    perspectives: tuple[Perspective, ...] = ()
    """What the plan's queries left out, as the query agent named it (H13-1)."""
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
    reasons: tuple[tuple[str, int], ...] = ()
    """Why lookups failed or were skipped: each distinct reason and how many runs gave it."""


class CitationSearch(_Frozen):
    """A snowball round whose selection was merged into the library."""

    snowball_version: int
    protocol_version: int | None
    approved_by: str | None
    seed_papers: int | None
    lookups: tuple[CitationLookups, ...]
    candidates: int | None
    """Candidates found that were not in the library yet."""
    shown: int | None
    """Of those, how many the agent was shown (it selects only from these)."""
    selected: int | None
    added: int
    draft_missing: str | None = None
    """Why the snowball draft could not be read; the round is then reported from its merge event."""
    unreadable_runs: int = 0
    """Lookup runs named by the draft that could not be read (left out of the table)."""


class ImportSearch(_Frozen):
    """A database export a person imported (H8-2), with their account of the search."""

    run_id: str
    source: str | None
    source_type: str | None
    platform: str | None = None
    query: str | None = None
    searched_on: date | None = None
    limits: str | None = None
    filters: str | None = None
    file: str | None = None
    file_sha256: str | None = None
    records: int
    """Records in the file, before any deduplication."""
    duplicates: int
    within_file_duplicates: int
    added: int
    imported_by: str | None = None
    imported_at: datetime | None = None
    protocol_version: int | None = None
    run_missing: str | None = None
    """Why the import run could not be read; the counts then come from its merge event."""


class GapReport(_Frozen):
    """The latest gap analysis as the appendix reports it."""

    version: int
    library_size: int
    gaps: tuple[Gap, ...]
    decisions: dict[str, DecidedGap]
    notes: str | None = None
    unreadable: str | None = None
    """Why the analysis file could not be read; the gaps are then empty."""


class SearchStrategy(_Frozen):
    """Everything the appendix reports."""

    plans: tuple[PlanSearch, ...]
    citation_searches: tuple[CitationSearch, ...]
    identification: Identification
    imports: tuple[ImportSearch, ...] = ()
    uploads_attached: int = 0
    """Uploaded PDFs that became the full text of an imported record (``ingest.attached``)."""
    gaps: GapReport | None = None
    """The latest gap analysis of the library and what the person decided (H13-2)."""
    recorded: tuple[RecordedSearch, ...] = ()
    """Queries run on each database's own site, with the records each returned (#1047)."""
    recorded_unreadable: str | None = None
    """Why the latest query-help plan could not be read; ``recorded`` is then empty."""


def _gap_report(store: Store) -> GapReport | None:
    try:
        latest = latest_analysis(store)
    except GapError as exc:
        version = store.list_versions("gap_analysis")[-1]
        return GapReport(
            version=version, library_size=0, gaps=(), decisions={}, unreadable=str(exc)
        )
    if latest is None:
        return None
    version, analysis = latest
    return GapReport(
        version=version,
        library_size=analysis.library_size,
        gaps=analysis.gaps,
        decisions=gap_decisions(store, version),
        notes=analysis.notes,
    )


def _gaps_md(report: GapReport) -> list[str]:
    out = ["## Gap analysis", ""]
    if report.unreadable:
        return [
            *out,
            f"Gap analysis v{report.version} could not be read ({report.unreadable}).",
            "",
        ]
    out += [
        f"Gap analysis v{report.version}: the gap agent read the protocol and the "
        f"{report.library_size} papers then in the library, without the reviewers' view of it, "
        "and named what the library lacks. Each gap is listed with the reviewer's decision on it "
        "(accepted, dismissed, or not decided).",
        "",
    ]
    if not report.gaps:
        out += ["The agent named no gap.", ""]
    for gap in report.gaps:
        decided = report.decisions.get(gap.id)
        verdict = (
            "not decided"
            if decided is None
            else f"{decided.decision} by {decided.by}"
            + (f": {' '.join(decided.note.split())}" if decided.note else "")
        )
        terms = f" Terms: {'; '.join(_code(t) for t in gap.terms)}." if gap.terms else ""
        missing, why = " ".join(gap.missing.split()), " ".join(gap.why.split())
        out.append(
            f"- {gap.id} ({GAP_KINDS[gap.kind].lower()}): {missing} {why}{terms} [{verdict}]"
        )
    if report.notes:
        out += ["", " ".join(report.notes.split())]
    return [*out, ""]


def search_strategy(store: Store) -> SearchStrategy:
    """The search strategy of ``store``'s review, read from its search log."""
    events = store.read("events")
    plans: list[PlanSearch] = []
    rounds: list[CitationSearch] = []
    for merge in _first_merges(events):
        if "plan_version" in merge.data:
            plans.append(_plan(store, events, merge))
        else:
            rounds.append(_round(store, events, merge))
    return SearchStrategy(
        plans=tuple(plans),
        citation_searches=tuple(rounds),
        identification=reported_identification(store),
        imports=_imports(store, events),
        uploads_attached=sum(1 for e in events if e.kind == INGEST_ATTACHED),
        gaps=_gap_report(store),
        **_recorded(store),
    )


def _recorded(store: Store) -> dict[str, Any]:
    """The recorded searches (#1047) as :class:`SearchStrategy` fields."""
    found, unreadable = recorded_searches(store)
    return {"recorded": found, "recorded_unreadable": unreadable}


def _imports(store: Store, events: list[Event]) -> tuple[ImportSearch, ...]:
    """The first ``papers.merged`` of each import run (H8-2), with the run's search details."""
    found: list[ImportSearch] = []
    seen: set[str] = set()
    for event in events:
        run_id = event.data.get(IMPORT_RUN)
        if event.kind != PAPERS_MERGED or not isinstance(run_id, str) or run_id in seen:
            continue
        seen.add(run_id)
        counted = ImportSearch(
            run_id=run_id,
            source=None,
            source_type=None,
            records=int(event.data.get("identified", 0)),
            duplicates=int(event.data.get("duplicates", 0)),
            within_file_duplicates=int(event.data.get("within_file_duplicates", 0)),
            added=int(event.data.get("added", 0)),
        )
        try:
            run = store.read_search_run(run_id)
        except (UnknownRecordError, CorruptProjectError) as exc:
            found.append(counted.model_copy(update={"run_missing": str(exc)}))
            continue
        found.append(
            counted.model_copy(
                update={
                    "source": run.database,
                    "source_type": run.source_type,
                    "platform": run.platform,
                    "query": run.query,
                    "searched_on": run.searched_on,
                    "limits": run.limits,
                    "filters": run.filters,
                    "file": run.file,
                    "file_sha256": run.file_sha256,
                    "records": run.records_in_file
                    if run.records_in_file is not None
                    else len(run.records),
                    "imported_by": run.by,
                    "imported_at": run.time,
                    "protocol_version": run.protocol_version,
                }
            )
        )
    return tuple(found)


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


def _first_attempt(events: list[Event], key: str, version: int) -> int:
    """Index of the first merge attempt (merged or failed) of ``key`` ``version``."""
    return next(
        i
        for i, e in enumerate(events)
        if e.kind in (PAPERS_MERGED, PAPERS_FAILED) and e.data.get(key) == version
    )


def _last_by(events: list[Event], end: int, match: Callable[[Event], bool]) -> str | None:
    """Who made the last event before ``end`` that ``match``es (a retry's ``by`` is not it)."""
    return next((e.by for e in reversed(events[:end]) if match(e)), None)


def _approved(stage: str) -> Callable[[Event], bool]:
    return lambda e: e.kind == "stage.approve" and e.stage == stage


def _plan(store: Store, events: list[Event], merge: Event) -> PlanSearch:
    version = int(merge.data["plan_version"])
    end = _first_attempt(events, "plan_version", version)
    queries_by = _last_by(
        events,
        end,
        lambda e: (
            e.kind == "stage.reopen"
            and e.stage == SEARCH_CHECKPOINT
            and e.data.get(QUERIES_APPROVED) == version
        ),
    )
    results_by = _last_by(events, end, _approved(merge.stage or SEARCH_CHECKPOINT))
    try:
        plan = plan_from_yaml(store.read_version("query_plan", version))
    except UnknownRecordError as exc:
        # the runs still say what was searched (identification lists the plan in missing_plans);
        # the plan's concepts and seed check are lost. Newest run per query, in run order.
        runs = {query_key(run.database, run.query): run for run in full_runs(store, version)}
        first = next(iter(runs.values()), None)
        return PlanSearch(
            plan_version=version,
            protocol_version=first.protocol_version if first else None,
            queries_approved_by=queries_by,
            results_approved_by=results_by,
            concepts=(),
            seeds=0,
            recall=None,
            missed_seeds=(),
            searches=tuple(_database_search(run.database, run.query, run) for run in runs.values()),
            plan_missing=str(exc),
        )
    # a run belongs to the query with its database and text: several per database (H13-1b)
    runs = {query_key(run.database, run.query): run for run in plan_runs(store, version)}
    searches = tuple(
        _database_search(q.database, q.query, runs.get(query_key(q.database, q.query)))
        for q in plan.queries
    )
    return PlanSearch(
        plan_version=version,
        protocol_version=plan.protocol_version,
        queries_approved_by=queries_by,
        results_approved_by=results_by,
        concepts=tuple((c.name, tuple(c.terms)) for c in plan.concepts),
        perspectives=plan.perspectives,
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


def _round(store: Store, events: list[Event], merge: Event) -> CitationSearch:
    version = int(merge.data["snowball_version"])
    end = _first_attempt(events, "snowball_version", version)
    approved_by = _last_by(events, end, _approved(merge.stage or SNOWBALL_CHECKPOINT))
    added = int(merge.data.get("added", 0))
    try:
        draft = draft_from_yaml(store.read_version("snowball", version))
    except (UnknownRecordError, CorruptProjectError, SnowballError) as exc:
        # the merge event still says what was added; what was looked up is lost
        return CitationSearch(
            snowball_version=version,
            protocol_version=None,
            approved_by=approved_by,
            seed_papers=None,
            lookups=(),
            candidates=None,
            shown=None,
            selected=None,
            added=added,
            draft_missing=str(exc),
        )
    runs: list[SearchRun] = []
    unreadable = 0
    for run_id in draft.lookups:
        try:
            runs.append(store.read_search_run(run_id))
        except (UnknownRecordError, CorruptProjectError):
            unreadable += 1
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
            reasons=tuple(
                Counter(
                    r.reason or "no reason recorded" for r in group if r.status != "ok"
                ).most_common()
            ),
        )
        for (database, direction), group in sorted(groups.items())
    )
    return CitationSearch(
        snowball_version=version,
        protocol_version=draft.protocol_version,
        approved_by=approved_by,
        seed_papers=len({r.seed_paper for r in runs if r.seed_paper}),
        lookups=lookups,
        candidates=len(draft.candidates),
        shown=sum(c.shown for c in draft.candidates),
        selected=len(draft.selected),
        added=added,
        unreadable_runs=unreadable,
    )


# ---- Markdown ------------------------------------------------------------------------------------


def search_strategy_md(strategy: SearchStrategy) -> str:
    """The appendix as Markdown, for the paper."""
    out = [
        "# Search strategy",
        "",
        "Written from the project's search log (`searches/` and `events.jsonl`). The searches a "
        "person ran on a database's own site, and the records each retrieved, are as they "
        "recorded them; everything else was logged as it happened. Times are UTC.",
        "",
        "## Database searches",
        "",
    ]
    if strategy.recorded:
        out += [
            "Queries the person ran on each database's own site, with the records each "
            "retrieved as the person recorded them:",
            "",
        ]
        for r in strategy.recorded:  # the query in a fence: it may span lines or hold a | (#1048)
            out += [
                f"### {r.database}",
                "",
                "| Field | Value |",
                "|---|---|",
                f"| Date of search | {r.searched_on or 'not recorded'} |",
                f"| Records retrieved | {r.retrieved} |",
                f"| Recorded by | {_cell(r.recorded_by)} |",
                *(
                    ["| Also imported | yes: its export is listed below, counted once |"]
                    if r.imported
                    else []
                ),
                "",
                "Query:",
                "",
                _fence(r.query),
                r.query,
                _fence(r.query),
                "",
            ]
        out += [
            f"Records retrieved in all: {sum(r.retrieved for r in strategy.recorded)}.",
            "",
        ]
    if strategy.recorded_unreadable:
        out += [f"The latest query plan could not be read: {strategy.recorded_unreadable}", ""]
    if not strategy.plans and not strategy.recorded and not strategy.imports:
        out += ["No database search was recorded.", ""]
    for plan in strategy.plans:
        out += _plan_md(plan)
    if strategy.imports:
        out += [
            "## Imported database exports",
            "",
            "Searches a person ran in the source's own interface and imported as the export file "
            "the source gave; the details below are theirs, recorded at import.",
            "",
        ]
        for imported in strategy.imports:
            out += _import_md(imported)
    out += ["## Citation searching", ""]
    if not strategy.citation_searches:
        out += ["No citation searching (snowballing) was added to the library.", ""]
    for found in strategy.citation_searches:
        out += _round_md(found)
    if strategy.gaps is not None:
        out += _gaps_md(strategy.gaps)
    ident = strategy.identification
    out += [
        "## Other sources",
        "",
        f"Papers uploaded by hand: {ident.records_from_uploads}.",
        *(
            [
                f"Uploaded PDFs that were the full text of an imported record (not counted "
                f"again): {strategy.uploads_attached}."
            ]
            if strategy.uploads_attached
            else []
        ),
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
        *(
            [
                "| Retrieved on the databases' own sites (recorded) | "
                f"{sum(r.records for r in ident.recorded)} |",
                "| Excluded before upload (screened on the database site) | "
                f"{ident.excluded_before_upload} |",
            ]
            if ident.recorded
            else []
        ),
        "",
        "The same counts as `prisma.json`.",
        "",
        "## Limits of the search",
        "",
        "- No date, language or publication-type filter is applied by the tool; any such limit "
        "is part of the query text shown above.",
        "- Each query retrieves at most its limit, the first records in the database's own "
        "ranking (arXiv: by relevance); the database total shows how many records matched. A "
        "limit shown as not recorded comes from a run made before limits were logged.",
    ]
    note = _rounds_note(len(strategy.citation_searches))
    out += [note, ""] if note else [""]
    return "\n".join(out)


def _plan_md(plan: PlanSearch) -> list[str]:
    out = [f"### Query plan v{plan.plan_version} ({_protocol(plan.protocol_version)})", ""]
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
        out += [f"- {name}: {'; '.join(_code(t) for t in terms)}" for name, terms in plan.concepts]
        out.append("")
    if plan.perspectives:
        out.append(
            "Perspectives the query agent named as missing from the queries it drafted (before "
            "any edit by a person):"
        )
        for view in plan.perspectives:
            terms = f" Terms: {'; '.join(_code(t) for t in view.terms)}." if view.terms else ""
            name, why = " ".join(view.name.split()), " ".join(view.why.split())
            out.append(f"- {PERSPECTIVE_KINDS[view.kind]}: {name}. {why}{terms}")
        out.append("")
    if plan.seeds:
        found = f"recall {round(plan.recall * 100)}%" if plan.recall is not None else "not checked"
        missed = f"; missed: {', '.join(plan.missed_seeds)}" if plan.missed_seeds else ""
        out += [f"Seed check: {_n(plan.seeds, 'known paper')}, {found}{missed}.", ""]
    elif plan.plan_missing is None:
        out += ["Seed check: no known papers were given.", ""]
    if not plan.searches:
        out += ["No full run of this plan was found.", ""]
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
            facts = f"Searched {when}: {_n(search.records, 'record')} retrieved{total}"
        else:
            facts = f"{search.status.capitalize()} {when}: {search.reason or 'no reason recorded'}"
        facts += f"; limit {search.limit if search.limit is not None else 'not recorded'}"
        facts += f"; run `{search.run_id}`."
    fence = _fence(search.query)
    return [head, "", facts, "", f"{fence}text", search.query, fence, ""]


def _import_md(found: ImportSearch) -> list[str]:
    out = [f"### {found.source or 'Source not recorded'} (import `{found.run_id}`)", ""]
    counts = (
        f"{_n(found.records, 'record')} in the file; duplicates removed: {found.duplicates} "
        f"({found.within_file_duplicates} within the file); added: {found.added}."
    )
    if found.run_missing is not None:
        return [*out, f"The import run could not be read ({found.run_missing}). {counts}", ""]
    out += [
        "| Field | Value |",
        "|---|---|",
        f"| Source | {_cell(found.source)} |",
        f"| Source type | {_cell(found.source_type)} |",
        f"| Platform | {_cell(found.platform)} |",
        f"| Date of search | {found.searched_on or 'not recorded'} |",
        f"| Limits | {_cell(found.limits)} |",
        f"| Filters | {_cell(found.filters)} |",
        f"| File | {_cell(found.file)} |",
        f"| SHA-256 | {_cell(found.file_sha256)} |",
        f"| Imported | {_when(found.imported_at)} by {_cell(found.imported_by)} "
        f"({_protocol(found.protocol_version)}) |",
        "",
        counts,
        "",
    ]
    query = found.query or ""
    fence = _fence(query)
    return [*out, f"{fence}text", query, fence, ""]


def _cell(value: str | None) -> str:
    """A Markdown table cell: ``none recorded`` when empty, pipes and newlines escaped."""
    if not value:
        return "none recorded"
    return " ".join(value.split()).replace("|", "\\|")


def _code(text: str) -> str:
    """``text`` as inline code, so wildcards such as ``child*`` are not read as Markdown."""
    ticks = "`" * (max((len(r) for r in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _protocol(version: int | None) -> str:
    return f"protocol v{version}" if version is not None else "protocol not recorded"


def _fence(text: str) -> str:
    """A code fence longer than any run of backticks in ``text``, so the query cannot close it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _round_md(found: CitationSearch) -> list[str]:
    out = [f"### Snowball v{found.snowball_version} ({_protocol(found.protocol_version)})", ""]
    approved = f"selection approved by {found.approved_by or 'not recorded'}"
    if found.draft_missing is not None:
        return [
            *out,
            f"The snowball draft could not be read ({found.draft_missing}), so its lookups are "
            f"not shown; {approved}; papers added after removing duplicates: {found.added}.",
            "",
        ]
    out += [
        f"Looked up from {_n(found.seed_papers, 'library paper')}; {approved}.",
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
    if found.unreadable_runs:
        one = found.unreadable_runs == 1
        runs = (
            "lookup run could not be read and is"
            if one
            else "lookup runs could not be read and are"
        )
        out += [f"{found.unreadable_runs} {runs} left out.", ""]
    why = [
        f"- {lk.database} {lk.direction}: {reason} ({n})"
        for lk in found.lookups
        for reason, n in lk.reasons
    ]
    if why:
        out += ["Why lookups failed or were skipped:", *why, ""]
    out += [
        f"Candidates found (not yet in the library): {found.candidates}, of which {found.shown} "
        f"were shown to the agent; selected: {found.selected}; added after removing duplicates: "
        f"{found.added}.",
        "",
    ]
    return out


def _rounds_note(rounds: int) -> str | None:
    if rounds == 0:
        return None  # "No citation searching" is already said above
    if rounds == 1:
        return (
            "- Citation searching is one round: the references and citations of the papers in "
            "the library at the time, not of the papers it added."
        )
    return (
        f"- Citation searching ran {rounds} rounds; each looked up the references and citations "
        "of the whole library at its time, including papers earlier rounds added."
    )


def _n(count: int | None, noun: str) -> str:
    """``1 record``, ``3 records``; ``None`` is "an unrecorded number of records"."""
    if count is None:
        return f"an unrecorded number of {noun}s"
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _when(time: datetime | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M") if time is not None else "at a time not recorded"


def search_strategy_csv(strategy: SearchStrategy) -> str:
    """The appendix as a table, by :data:`STRATEGY_COLUMNS`: a ``plan`` row for each plan whose file
    is missing, a ``database`` row per database search, a ``snowball`` row per round (papers added),
    a ``references`` or ``citations`` row per citation source and direction in each round, and one
    ``upload`` row (its count is ``prisma.json``'s)."""
    rows: list[list[str]] = []
    for plan in strategy.plans:
        if plan.plan_missing or not plan.searches:
            missing = f"plan file missing ({plan.plan_missing})" if plan.plan_missing else ""
            none = "" if plan.searches else "no full run of this plan was found"
            rows.append(
                [
                    "plan",
                    str(plan.plan_version),
                    _num(plan.protocol_version),
                    "",
                    "",
                    "",
                    "not recorded",
                    "; ".join(x for x in (missing, none) if x),
                    "",
                    "",
                    "",
                    "",
                    plan.queries_approved_by or "",
                ]
            )
        for s in plan.searches:
            rows.append(
                [
                    "database",
                    str(plan.plan_version),
                    _num(plan.protocol_version),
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
        why: list[str] = []
        if found.draft_missing:
            why.append(f"draft could not be read ({found.draft_missing})")
        if found.unreadable_runs:
            why.append(f"{found.unreadable_runs} lookup run(s) could not be read and are left out")
        rows.append(
            [
                "snowball",
                str(found.snowball_version),
                _num(found.protocol_version),
                "",
                "",
                "",
                "not recorded" if found.draft_missing else "merged",
                "; ".join(why),
                str(found.added),
                "",
                "",
                "",
                found.approved_by or "",
            ]
        )
        for lk in found.lookups:
            rows.append(
                [
                    lk.direction,
                    str(found.snowball_version),
                    _num(found.protocol_version),
                    lk.database,
                    "",
                    _iso(lk.first),
                    f"ok {lk.ok}; failed {lk.failed}; skipped {lk.skipped}",
                    "; ".join(f"{reason} ({n})" for reason, n in lk.reasons),
                    str(lk.records),
                    "",
                    ", ".join(str(n) for n in lk.limits),
                    "",
                    found.approved_by or "",
                ]
            )
    for imp in strategy.imports:
        rows.append(
            [
                "import",
                "",
                _num(imp.protocol_version),
                imp.source or "",
                imp.query or "",
                imp.searched_on.isoformat() if imp.searched_on else "",
                "not recorded" if imp.run_missing else "imported",
                f"import run could not be read ({imp.run_missing})" if imp.run_missing else "",
                str(imp.records),
                "",
                "",
                imp.run_id,
                imp.imported_by or "",
                imp.platform or "",
                imp.limits or "",
                imp.filters or "",
                imp.source_type or "",
                imp.file or "",
                imp.file_sha256 or "",
            ]
        )
    for ran in strategy.recorded:
        rows.append(
            [
                "recorded",
                "",
                "",
                ran.database,
                ran.query,
                ran.searched_on.isoformat() if ran.searched_on else "",
                "recorded",
                "",
                str(ran.retrieved),
                "",
                "",
                "also imported: its import row reports it, counted once" if ran.imported else "",
                ran.recorded_by or "",
            ]
        )
    if strategy.recorded_unreadable:
        reason = f"query plan could not be read ({strategy.recorded_unreadable})"
        rows.append(["recorded", "", "", "", "", "", "not recorded", reason])
    uploads = strategy.identification.records_from_uploads
    rows.append(["upload", "", "", "", "", "", "", "", str(uploads), "", "", "", ""])
    width = len(STRATEGY_COLUMNS)
    return table(STRATEGY_COLUMNS, [row + [""] * (width - len(row)) for row in rows])


def _iso(time: datetime | None) -> str:
    return time.isoformat() if time is not None else ""


def _num(value: int | None) -> str:
    return "" if value is None else str(value)


def export_strategy(store: Store) -> list[str]:
    """Write the appendix (Markdown and CSV) under ``reports/``; returns the file names."""
    strategy = search_strategy(store)
    store.write_report_artifact(STRATEGY_MD, search_strategy_md(strategy))
    store.write_report_artifact(STRATEGY_CSV, search_strategy_csv(strategy))
    return [STRATEGY_MD, STRATEGY_CSV]
