"""PRISMA identification counts, computed from the log (SPEC §2 rule 3, backlog H2-5).

Nothing here is typed in by a person or a model. Every number comes from
``searches/<run_id>.json`` (the ``full`` runs of each plan whose results were approved and merged)
and from ``events.jsonl`` (``ingest.done`` for uploads, ``papers.merged`` for duplicates). Screening
and inclusion counts (:func:`prisma`) come from the final decision record (H3) and the final
answers (H4); :func:`render_prisma` draws them as a Mermaid flowchart (H4-4).

A systematic review screens in two phases and reports the PRISMA 2020 flow instead
(:func:`prisma_2020`, H8-7); :func:`prisma_flow` picks the one a project reports.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.answers import adopted_questions, final_answers
from literate.core.decisions import (
    FILTER,
    FULLTEXT,
    OTHER,
    final_decisions,
    included_papers,
    latest_agent_decisions,
)
from literate.core.flow import PAPERS_MERGED, plan_runs
from literate.core.fulltext import report_states
from literate.core.models import SearchRun
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.core.studies import studies

IMPORT_RUN = "import_run_id"
"""The key of a ``papers.merged`` event that merged an imported search export (H8-0, contract C8);
its value is the import's :class:`~literate.core.models.SearchRun` id."""
INGEST_DONE = "ingest.done"
"""The upload event (``literate.ingest.ingest.INGEST_DONE``; core does not import ingest)."""


class DatabaseCount(BaseModel):
    """One database's contribution: what it returned and what it reported as its total."""

    model_config = ConfigDict(frozen=True)

    database: str
    plan_version: int
    """The query plan the run executed; ``0`` for a search a person ran and imported (H8-2)."""
    run_id: str
    status: str
    records: int
    """Records retrieved and screened for duplicates."""
    total: int | None
    """The database's own hit count for the query (``None`` if it gave none)."""
    reason: str | None = None


class SourceCount(BaseModel):
    """One source's records as identified, before duplicates were removed."""

    model_config = ConfigDict(frozen=True)

    source: str
    source_type: str
    """``database``, ``register``, ``website`` or ``other`` (contract C8); ``database`` for a
    connector search."""
    run_id: str
    records: int


class Identification(BaseModel):
    """The identification box of a PRISMA flow diagram."""

    model_config = ConfigDict(frozen=True)

    databases: tuple[DatabaseCount, ...] = ()
    records_from_databases: int = 0
    records_from_uploads: int = 0
    duplicates_removed: int = 0
    records_after_duplicates_removed: int = 0
    """Database and upload records left after duplicates were removed."""
    records_from_citation_searching: int = 0
    """Other methods: papers snowballing added to the library (selected and new)."""
    missing_plans: tuple[int, ...] = ()
    """Merged plans whose file is gone: their records come from the merge event, with no
    per-database breakdown (a project restored from a partial copy)."""
    recorded: tuple[SourceCount, ...] = ()
    """Searches the person ran on the databases' own sites and recorded, not also imported (#1047,
    #1056): the records each retrieved. The papers found are uploaded."""
    excluded_before_upload: int = 0
    """Records the recorded searches retrieved that were not uploaded: screened on the database
    site (the owner's rule of 2027-01-01). Recorded total less uploads, never below 0."""


def identification(store: Store) -> Identification:
    """The identification counts of ``store``'s review so far."""
    events = store.read("events")
    uploads = {
        str(e.data["paper_id"]) for e in events if e.kind == INGEST_DONE and "paper_id" in e.data
    }
    # the first merge of each version counts: a later one (a retry) finds only duplicates of it
    merges = []
    imports = []
    snowball_added = 0
    seen: set[tuple[str, int | str]] = set()
    for event in events:
        if event.kind != PAPERS_MERGED:
            continue
        if "plan_version" in event.data:
            key = "plan_version"
        elif "snowball_version" in event.data:
            key = "snowball_version"
        elif IMPORT_RUN in event.data:
            run_marker: tuple[str, int | str] = (IMPORT_RUN, str(event.data[IMPORT_RUN]))
            if run_marker not in seen:
                seen.add(run_marker)
                imports.append(event)
            continue
        else:
            raise ValueError(
                f"a {PAPERS_MERGED} event names neither a plan nor a snowball version, "
                "nor an import"
            )
        marker: tuple[str, int | str] = (key, int(event.data[key]))
        if marker in seen:
            continue
        seen.add(marker)
        if key == "plan_version":
            merges.append(event)
        else:
            snowball_added += int(event.data.get("added", 0))
    databases: list[DatabaseCount] = []
    duplicates = 0
    added = 0
    from_missing_plans = 0
    missing_plans: list[int] = []
    for merge in merges:
        plan_version = int(merge.data["plan_version"])
        duplicates += int(merge.data.get("duplicates", 0))
        added += int(merge.data.get("added", 0))
        try:
            runs = plan_runs(store, plan_version)
        except UnknownRecordError:
            missing_plans.append(plan_version)
            from_missing_plans += int(merge.data.get("identified", 0))
            continue
        databases.extend(
            DatabaseCount(
                database=run.database,
                plan_version=plan_version,
                run_id=run.run_id,
                status=run.status,
                records=len(run.records),
                total=run.total,
                reason=run.reason,
            )
            for run in runs
        )
    for merge in imports:  # a person's own search, imported from its export (H8-2)
        duplicates += int(merge.data.get("duplicates", 0))
        added += int(merge.data.get("added", 0))
        run = store.read_search_run(str(merge.data[IMPORT_RUN]))
        databases.append(
            DatabaseCount(
                database=run.database,
                plan_version=0,
                run_id=run.run_id,
                status=run.status,
                records=run.records_in_file
                if run.records_in_file is not None
                else len(run.records),
                total=run.total,
                reason=run.reason,
            )
        )
    from_databases = sum(d.records for d in databases) + from_missing_plans
    recorded = recorded_sources(store)
    return Identification(
        recorded=recorded,
        excluded_before_upload=max(0, sum(r.records for r in recorded) - len(uploads)),
        databases=tuple(databases),
        records_from_databases=from_databases,
        records_from_uploads=len(uploads),
        duplicates_removed=duplicates,
        records_after_duplicates_removed=len(uploads) + added,
        records_from_citation_searching=snowball_added,
        missing_plans=tuple(missing_plans),
    )


class Screening(BaseModel):
    """The screening box: what the final decision record says about every decided paper."""

    model_config = ConfigDict(frozen=True)

    screened: int = 0
    """Papers with a final screening decision."""
    excluded: int = 0
    excluded_by_criterion: dict[str, int] = {}
    """Excluded papers by deciding criterion id; a decision naming several counts under each."""
    unsure: int = 0
    """Papers whose final decision is ``unsure``."""
    agent_screened_person_checked: int = 0
    """Papers the agent screened and a person then confirmed or overturned."""
    agent_screened_unchecked: int = 0
    """Papers whose final decision is the agent's (the bundle let it stand)."""
    people_only: int = 0
    """Papers a person decided with no agent decision (labels, manual screening)."""
    awaiting: int = 0
    """Library papers without a final decision yet (an export before the filter finished)."""


class Inclusion(BaseModel):
    """The included box."""

    model_config = ConfigDict(frozen=True)

    included: int = 0
    not_retrieved: int = 0
    """Included papers without page text (no PDF): reports not retrieved."""
    with_answers: int = 0
    """Included papers with a final answer to every question of the adopted protocol."""


class Prisma(BaseModel):
    """The whole flow: identification, screening, inclusion; every number from the log."""

    model_config = ConfigDict(frozen=True)

    protocol_version: int
    identification: Identification
    screening: Screening
    inclusion: Inclusion


def prisma(store: Store) -> Prisma:
    """The PRISMA counts of ``store``, computed from the log and the decision record."""
    final = final_decisions(store)
    agent = latest_agent_decisions(store)
    by_criterion: dict[str, int] = {}
    excluded = unsure = checked = unchecked = people = 0
    for paper, item in final.items():
        decision = item.decision
        if decision.decision == "exclude":
            excluded += 1
            for criterion in decision.criterion.split(","):
                by_criterion[criterion] = by_criterion.get(criterion, 0) + 1
        elif decision.decision == "unsure":
            unsure += 1
        if item.source == "agent":
            unchecked += 1
        elif paper in agent:
            checked += 1
        else:
            people += 1
    included = included_papers(store)
    questions = set(adopted_questions(store))
    answers = final_answers(store)
    no_text = 0
    for paper in included:
        try:
            pages = store.read_pages(paper)
        except UnknownRecordError:
            pages = []
        if not any(p.text.strip() for p in pages):
            no_text += 1
    return Prisma(
        protocol_version=store.meta.protocol_version,
        identification=identification(store),
        screening=Screening(
            screened=len(final),
            excluded=excluded,
            excluded_by_criterion=dict(sorted(by_criterion.items())),
            unsure=unsure,
            agent_screened_person_checked=checked,
            agent_screened_unchecked=unchecked,
            people_only=people,
            awaiting=len(store.list_papers()) - len(final),
        ),
        inclusion=Inclusion(
            included=len(included),
            not_retrieved=no_text,
            with_answers=sum(
                1 for p in included if questions and questions <= answers.get(p, {}).keys()
            ),
        ),
    )


def render_prisma(counts: Prisma | Prisma2020) -> str:
    """A PRISMA flow diagram as a Mermaid flowchart in Markdown; deterministic.

    A :class:`Prisma2020` flow is drawn by :func:`render_prisma_2020`.
    """
    if isinstance(counts, Prisma2020):
        return render_prisma_2020(counts)
    ident = counts.identification
    screen = counts.screening
    inc = counts.inclusion
    reasons = "<br/>".join(f"{c}: {n}" for c, n in screen.excluded_by_criterion.items())
    lines = [
        "# PRISMA flow",
        "",
        f"Protocol v{counts.protocol_version}. Every number is computed from the project log.",
        "",
        "```mermaid",
        "flowchart TD",
        f'    db["Records from databases (n = {ident.records_from_databases})"]',
        f'    up["Records uploaded (n = {ident.records_from_uploads})"]',
        *_recorded_nodes(ident),
        f'    cs["Records from citation searching (n = {ident.records_from_citation_searching})"]',
        f'    dup["Duplicates removed (n = {ident.duplicates_removed})"]',
        f'    scr["Records screened (n = {screen.screened})"]',
        f'    exc["Records excluded (n = {screen.excluded})'
        + (f"<br/>{reasons}" if reasons else "")
        + '"]',
        f'    uns["Unsure (n = {screen.unsure})"]',
        f'    nr["Reports not retrieved (n = {inc.not_retrieved})"]',
        f'    inc["Studies included (n = {inc.included})<br/>with answers: {inc.with_answers}"]',
        "    db --> dup",
        "    up --> dup",
        "    dup --> scr",
        "    cs --> scr",
        "    scr --> exc",
        "    scr --> uns",
        "    scr --> inc",
        "    inc --> nr",
        *(
            [f'    wait["Awaiting screening (n = {screen.awaiting})"]', "    dup --> wait"]
            if screen.awaiting
            else []
        ),
        "```",
        "",
        (
            f"Screening: {screen.agent_screened_person_checked} screened by the agent and checked "
            f"by a person, {screen.agent_screened_unchecked} by the agent alone, "
            f"{screen.people_only} by people only."
        ),
        *(
            [
                "",
                "Search plan file missing for version "
                + ", ".join(str(v) for v in ident.missing_plans)
                + ": its records come from the merge event, with no per-database breakdown.",
            ]
            if ident.missing_plans
            else []
        ),
        *(
            ["", note]
            if ident.recorded
            and (
                note := _more_uploaded(
                    sum(r.records for r in ident.recorded), ident.records_from_uploads
                )
            )
            else []
        ),
    ]
    return "\n".join(lines) + "\n"


# ---- PRISMA 2020: the two-phase flow of a systematic review (H8-7) --------------------------
#
# Page MJ, McKenzie JE, Bossuyt PM, et al. The PRISMA 2020 statement: an updated guideline for
# reporting systematic reviews. BMJ 2021;372:n71, figure 1 and the template "new systematic
# reviews which included searches of databases, registers and other sources"
# (prisma-statement.org). Its terms: a *record* is a title or abstract (identification and
# title/abstract screening), a *report* is a document (full text: sought, not retrieved, assessed,
# excluded with reasons), and a *study* may have several reports (H8-0, contracts C3 to C5).

DATABASES_AND_REGISTERS = "databases_and_registers"
OTHER_METHODS = "other_methods"
OTHER_METHOD_VIA = ("upload", "snowball")
"""``found_via`` heads of papers identified by other methods: uploads that matched no imported
record (an upload that matched one attaches to it and keeps its ``found_via``; an upload that a
later import matched counts as that import's) and citation searching."""
OTHER_SOURCE_TYPES = ("website", "other")
"""Import source types PRISMA 2020 puts in the other-methods column (websites, organisations)."""


class FlowColumn(BaseModel):
    """One column of the PRISMA 2020 flow, from records screened to reports included.

    The arithmetic holds by construction and is checked in ``tests/core/test_prisma_2020.py``:
    screened - excluded = sought; sought - not retrieved - awaiting assessment = assessed;
    assessed - excluded - unsure = included.
    """

    model_config = ConfigDict(frozen=True)

    records_identified: int = 0
    """Library papers of this column (after duplicates were removed)."""
    awaiting_screening: int = 0
    """Records with no final title/abstract decision yet."""
    records_screened: int = 0
    records_excluded: int = 0
    reports_sought: int = 0
    """Records whose final title/abstract decision is ``include`` or ``unsure`` (contract C3)."""
    reports_not_retrieved: int = 0
    """Reports whose newest retrieval record is ``not_retrieved`` (contract C4): never assessed."""
    awaiting_assessment: int = 0
    """Reports sought and not marked not retrieved, with no final full-text decision yet."""
    reports_assessed: int = 0
    reports_excluded: int = 0
    reports_excluded_by_reason: dict[str, int] = {}
    """Full-text exclusions by their one reason: a protocol exclusion criterion id, or ``other``."""
    reports_unsure: int = 0
    """Reports whose final full-text decision is still ``unsure``."""
    reports_included: int = 0


class Prisma2020(BaseModel):
    """The PRISMA 2020 flow of a systematic review; every number from the log."""

    model_config = ConfigDict(frozen=True)

    checklist: str = "PRISMA 2020"
    protocol_version: int
    sources: tuple[SourceCount, ...] = ()
    """Database, register and other-source records per search run and import."""
    records_from_databases: int = 0
    records_from_registers: int = 0
    records_from_other_sources: int = 0
    """Imports from websites or other sources (the other-methods column)."""
    records_uploaded: int = 0
    """Uploads that matched no imported record (other methods); an upload an import's record
    matched later counts in that import's column (:func:`imports_matching_uploads`)."""
    records_from_citation_searching: int = 0
    records_from_recorded_searches: int = 0
    """Records the searches run on the databases' own sites retrieved, as the person recorded them
    (#1047, #1056); not in ``records_from_databases``, which counts records Literate holds. The
    diagram's Databases line shows both."""
    uploads_from_recorded_searches: bool = False
    """With recorded searches, uploads are the papers they found: the databases column, not
    other methods (#1056)."""
    excluded_before_upload: int = 0
    """Recorded records not uploaded, screened on the database site (#1056): recorded total less
    the uploads, never below 0."""
    duplicates_removed: int = 0
    """Duplicate records removed before screening: :func:`identification`'s count, which reads
    the merge events of searches and imports, less the import records that matched an earlier
    upload (:func:`imports_matching_uploads`): those identified the paper in the import's column."""
    databases_and_registers: FlowColumn
    other_methods: FlowColumn
    studies_included: int = 0
    """Distinct studies (contract C5) of the included reports of both columns."""
    reports_of_included_studies: int = 0
    included_study_ids: tuple[str, ...] = ()


def uses_prisma_2020(store: Store) -> bool:
    """Whether ``store``'s review is reported with the two-phase PRISMA 2020 flow: its review type
    screens full text (``filter.fulltext``, contract C2). Scoping and rapid reviews keep the
    one-phase flow of :func:`prisma`, unchanged."""
    return FULLTEXT in store.settings.checkpoints


def prisma_flow(store: Store) -> Prisma | Prisma2020:
    """The flow ``store``'s review reports: PRISMA 2020 for a systematic review, else
    :func:`prisma`."""
    return prisma_2020(store) if uses_prisma_2020(store) else prisma(store)


def _imports(store: Store) -> list[SearchRun]:
    runs = (store.read_search_run(r) for r in store.list_search_runs())
    return [r for r in runs if r.kind == "import"]


def _reason(criterion: str, order: list[str]) -> str:
    """A full-text exclusion's one reason: the first of its criteria in protocol order (C3).

    Ids outside the protocol (``other``, ``manual``) are kept as written, the first one standing;
    a criterion with no id at all is ``other``."""
    ids = [c.strip() for c in criterion.split(",") if c.strip()]
    known = [c for c in order if c in ids]
    return known[0] if known else (ids[0] if ids else OTHER)


def imports_matching_uploads(store: Store) -> dict[str, str]:
    """Uploaded papers that a later import's record matched, each with that import's run id.

    An upload made before the search export that also holds it stays ``found_via: upload`` (the
    import's record is merged into it as a duplicate, ``papers.merged`` ``merges``), yet the paper
    was identified by that search: PRISMA 2020 counts it in the search's column, not as an upload
    that matched no search (#430). The first import that matched it wins.
    """
    imported = {r.run_id for r in _imports(store)}
    uploads = {p for p in store.list_papers() if store.read_paper(p).found_via == "upload"}
    found: dict[str, str] = {}
    for event in store.read("events"):
        run = event.data.get(IMPORT_RUN)
        if event.kind != PAPERS_MERGED or run not in imported:
            continue
        for pair in event.data.get("merges") or []:
            into = str(pair[1]) if isinstance(pair, list) and len(pair) == 2 else None
            if into in uploads:
                found.setdefault(into, str(run))
    return found


def prisma_2020(store: Store) -> Prisma2020:
    """The PRISMA 2020 flow of ``store``: records per source, duplicates removed, both screening
    phases, reports not retrieved, exclusions per reason, and studies versus reports."""
    ident = identification(store)
    imports = _imports(store)
    import_ids = {r.run_id for r in imports}
    sources = [
        SourceCount(source=d.database, source_type="database", run_id=d.run_id, records=d.records)
        for d in ident.databases
        if d.run_id not in import_ids
    ]
    sources += [
        SourceCount(
            source=r.database,
            source_type=r.source_type or "database",
            run_id=r.run_id,
            records=r.records_in_file if r.records_in_file is not None else r.hits,
        )
        for r in imports
    ]
    recorded = ident.recorded
    sources += list(recorded)
    imported = {r.run_id: r.source_type or "database" for r in imports}
    # connector searches: identification() less any import it lists, plus missing plan files
    listed = sum(d.records for d in ident.databases)
    searched = sum(d.records for d in ident.databases if d.run_id not in import_ids) + (
        ident.records_from_databases - listed if ident.missing_plans else 0
    )
    by_type: dict[str, int] = {}
    for s in sources:
        if s.run_id in import_ids:
            by_type[s.source_type] = by_type.get(s.source_type, 0) + s.records

    columns: dict[str, list[str]] = {DATABASES_AND_REGISTERS: [], OTHER_METHODS: []}
    matched = imports_matching_uploads(store)
    uploaded = 0
    for paper_id in store.list_papers():
        via = store.read_paper(paper_id).found_via
        if via == "upload" and paper_id in matched:
            via = f"import:{matched[paper_id]}"  # found by that search too: its column, not upload
        head, _, run = via.partition(":")
        uploaded += via == "upload"
        # with recorded searches, an upload is a paper they found: the databases column (#1056)
        other_via = ("snowball",) if recorded else OTHER_METHOD_VIA
        elsewhere = head in other_via or imported.get(run) in OTHER_SOURCE_TYPES
        columns[OTHER_METHODS if elsewhere else DATABASES_AND_REGISTERS].append(paper_id)

    order = [c.id for c in _protocol(store).exclusion] if store.meta.protocol_version else []
    screened = final_decisions(store, FILTER)
    assessed = final_decisions(store, FULLTEXT)
    # each sought report's full-text state, worked out once for every count of it (H9-2): a
    # report of an included study is an included report unless a person excluded it (H8-11)
    _, state, _ = report_states(store, assessed)
    included: list[str] = []

    def column(papers: list[str]) -> FlowColumn:
        sc = [p for p in papers if p in screened]
        sought = [p for p in sc if p in state]
        missing = [p for p in sought if state[p] == "not_retrieved"]
        done = [p for p in sought if state[p] not in ("not_retrieved", "undecided")]
        out = [p for p in done if state[p] == "exclude"]
        reasons: dict[str, int] = {}
        for p in out:
            key = _reason(assessed[p].decision.criterion, order)
            reasons[key] = reasons.get(key, 0) + 1
        inc = [p for p in done if state[p] == "include"]
        included.extend(inc)
        return FlowColumn(
            records_identified=len(papers),
            awaiting_screening=len(papers) - len(sc),
            records_screened=len(sc),
            records_excluded=len(sc) - len(sought),
            reports_sought=len(sought),
            reports_not_retrieved=len(missing),
            awaiting_assessment=len(sought) - len(missing) - len(done),
            reports_assessed=len(done),
            reports_excluded=len(out),
            reports_excluded_by_reason=dict(sorted(reasons.items())),
            reports_unsure=sum(1 for p in done if state[p] == "unsure"),
            reports_included=len(inc),
        )

    main = column(columns[DATABASES_AND_REGISTERS])
    other = column(columns[OTHER_METHODS])
    owner = {p: s.study_id for s in studies(store).values() for p in s.report_ids}
    study_ids = tuple(dict.fromkeys(owner.get(p, p) for p in included))
    return Prisma2020(
        protocol_version=store.meta.protocol_version,
        sources=tuple(sources),
        records_from_databases=searched + by_type.get("database", 0),
        records_from_registers=by_type.get("register", 0),
        records_from_other_sources=sum(by_type.get(t, 0) for t in OTHER_SOURCE_TYPES),
        records_uploaded=uploaded,
        records_from_citation_searching=ident.records_from_citation_searching,
        records_from_recorded_searches=sum(r.records for r in recorded),
        uploads_from_recorded_searches=bool(recorded),
        excluded_before_upload=max(0, sum(r.records for r in recorded) - uploaded),
        # an import's record that matched an earlier upload is that paper, now in the import's
        # column: it identified the paper, so it is not a duplicate removed (#430)
        duplicates_removed=ident.duplicates_removed - len(matched),
        databases_and_registers=main,
        other_methods=other,
        studies_included=len(study_ids),
        reports_of_included_studies=len(included),
        included_study_ids=study_ids,
    )


def reported_identification(store: Store) -> Identification:
    """:func:`identification` as ``store``'s review reports it in its texts (the report's
    Methods, ``methods.md``, the search-strategy appendix), so they match ``prisma.json``.

    A review with the PRISMA 2020 flow takes its uploads and duplicates removed from
    :func:`prisma_2020`: an import record that matched an earlier upload is not a duplicate
    removed, and that upload counts in the import's column (#430, H9-2). The records left after
    duplicates were removed move by the same differences, so databases + uploads - duplicates
    still equals them even where the paper records and the ingest events give different upload
    counts. Any other review reports :func:`identification` as it is.
    """
    ident = identification(store)
    if not uses_prisma_2020(store):
        return ident
    flow = prisma_2020(store)
    return ident.model_copy(
        update={
            "records_from_uploads": flow.records_uploaded,
            "excluded_before_upload": flow.excluded_before_upload,
            "duplicates_removed": flow.duplicates_removed,
            "records_after_duplicates_removed": ident.records_after_duplicates_removed
            + (flow.records_uploaded - ident.records_from_uploads)
            - (flow.duplicates_removed - ident.duplicates_removed),
        }
    )


def _protocol(store: Store) -> Protocol:
    return protocol_from_yaml(store.read_version("protocol", store.meta.protocol_version))


def _label(text: str) -> str:
    """User-supplied text made safe inside a double-quoted Mermaid label."""
    return " ".join(text.split()).replace("&", "&amp;").replace('"', "#quot;").replace("<", "&lt;")


def _n(label: str, n: int) -> str:
    return f"{label} (n = {n})"


def _column_nodes(c: FlowColumn, key: str, screen: bool) -> list[str]:
    """The screening boxes of one column; ``screen`` draws title/abstract screening."""
    reasons = "".join(f"<br/>{_label(r)}: {n}" for r, n in c.reports_excluded_by_reason.items())
    nodes = []
    if screen:
        nodes += [
            f'    {key}_scr["{_n("Records screened", c.records_screened)}"]',
            f'    {key}_exc["{_n("Records excluded", c.records_excluded)}"]',
            f"    {key}_scr --> {key}_exc",
            f"    {key}_scr --> {key}_sought",
        ]
        if c.awaiting_screening:
            nodes.append(f'    {key}_ws["{_n("Awaiting screening", c.awaiting_screening)}"]')
    nodes += [
        f'    {key}_sought["{_n("Reports sought for retrieval", c.reports_sought)}"]',
        f'    {key}_nr["{_n("Reports not retrieved", c.reports_not_retrieved)}"]',
        f'    {key}_ass["{_n("Reports assessed for eligibility", c.reports_assessed)}"]',
        f'    {key}_rx["{_n("Reports excluded", c.reports_excluded)}{reasons}"]',
        f"    {key}_sought --> {key}_nr",
        f"    {key}_sought --> {key}_ass",
        f"    {key}_ass --> {key}_rx",
        f"    {key}_ass --> inc",
    ]
    if c.awaiting_assessment:
        nodes.append(f'    {key}_wa["{_n("Awaiting assessment", c.awaiting_assessment)}"]')
        nodes.append(f"    {key}_sought --> {key}_wa")
    if c.reports_unsure:
        nodes.append(f'    {key}_un["{_n("Reports still unsure", c.reports_unsure)}"]')
        nodes.append(f"    {key}_ass --> {key}_un")
    return nodes


def render_prisma_2020(counts: Prisma2020) -> str:
    """The PRISMA 2020 flow diagram (Page et al., BMJ 2021, figure 1) as Mermaid; deterministic.

    Two columns: identification via databases and registers, and via other methods. PRISMA 2020's
    other-methods column starts at reports sought; Literate screens every record's title and
    abstract, so that column also shows records screened and excluded, and its arithmetic holds.
    """
    main, other = counts.databases_and_registers, counts.other_methods
    # uploads are the recorded searches' papers, in the databases column (#1056)
    other_uploads = 0 if counts.uploads_from_recorded_searches else counts.records_uploaded
    sources = "".join(
        f"<br/>{_label(s.source)}: {s.records}"
        for s in counts.sources
        if s.source_type not in OTHER_SOURCE_TYPES
    )
    elsewhere = "".join(
        f"<br/>{_label(s.source)}: {s.records}"
        for s in counts.sources
        if s.source_type in OTHER_SOURCE_TYPES
    )
    lines = [
        "# PRISMA 2020 flow",
        "",
        f"Protocol v{counts.protocol_version}. Every number is computed from the project log.",
        "",
        "```mermaid",
        "flowchart TD",
        "    subgraph dr [Identification of studies via databases and registers]",
        f'    id_db["Records identified from:<br/>'
        f"{_n('Databases', counts.records_from_databases + counts.records_from_recorded_searches)}"
        f'<br/>{_n("Registers", counts.records_from_registers)}{sources}"]',
        f'    dup["Records removed before screening:<br/>'
        f"{_n('Duplicate records removed', counts.duplicates_removed)}"
        + (
            "<br/>"
            + _n(
                "Excluded before upload (screened on the database site)",
                counts.excluded_before_upload,
            )
            if counts.uploads_from_recorded_searches
            else ""
        )
        + '"]',
        "    id_db --> dup",
        "    dup --> dr_scr",
        *_column_nodes(main, "dr", screen=True),
        *(["    dup --> dr_ws"] if main.awaiting_screening else []),
        "    end",
        "    subgraph om [Identification of studies via other methods]",
        f'    id_om["Records identified from:<br/>{_n("Uploads", other_uploads)}'
        f"<br/>{_n('Citation searching', counts.records_from_citation_searching)}"
        f'<br/>{_n("Websites and other sources", counts.records_from_other_sources)}{elsewhere}"]',
        "    id_om --> om_scr",
        *_column_nodes(other, "om", screen=True),
        *(["    id_om --> om_ws"] if other.awaiting_screening else []),
        "    end",
        f'    inc["{_n("Studies included in review", counts.studies_included)}<br/>'
        f'{_n("Reports of included studies", counts.reports_of_included_studies)}"]',
        "```",
        "",
        *(
            [
                "The databases were searched on their own sites; the person recorded the records "
                "each search retrieved and uploaded the papers found. Records not uploaded were "
                "screened on the database site: they are the records excluded before upload.",
                "",
            ]
            if counts.uploads_from_recorded_searches
            else []
        ),
        *(
            [note, ""]
            if counts.uploads_from_recorded_searches
            and (
                note := _more_uploaded(
                    counts.records_from_recorded_searches, counts.records_uploaded
                )
            )
            else []
        ),
        (
            "Records identified by other methods (citation searching, and websites or other "
            "sources) were screened"
            if counts.uploads_from_recorded_searches
            else "Records identified by other methods (uploads that matched no imported record, "
            "and citation searching) were screened"
        )
        + " on title and abstract like the others, so that column also shows records screened and "
        "excluded. Records with a final *unsure* at title and "
        "abstract went on to full text. Each full-text exclusion has one reason: the first "
        "exclusion criterion that applies, in protocol order, or *other*.",
    ]
    return "\n".join(lines) + "\n"


def recorded_sources(store: Store) -> tuple[SourceCount, ...]:
    """The searches the person ran on the databases' own sites and recorded (#1047), as sources
    of the flow diagram (#1056). A search whose export was also imported is left out: the import
    counts it. An unreadable plan gives none (the checklists say why)."""
    from literate.core.recorded import recorded_searches  # it reads IMPORT_RUN from here

    found, _ = recorded_searches(store)
    return tuple(
        SourceCount(
            source=r.database,
            source_type="database",
            run_id=f"recorded:v{r.version}:{i}",
            records=r.retrieved,
        )
        for i, r in enumerate(found, 1)
        if not r.imported
    )


def _recorded_nodes(ident: Identification) -> list[str]:
    """The one-phase flow's nodes for recorded searches: their records, those not uploaded."""
    if not ident.recorded:
        return []
    each = "".join(f"<br/>{_label(r.source)}: {r.records}" for r in ident.recorded)
    total = sum(r.records for r in ident.recorded)
    return [
        f'    rec["Records identified on the databases\' own sites (n = {total}){each}"]',
        '    ebu["Excluded before upload, screened on the database site '
        f'(n = {ident.excluded_before_upload})"]',
        "    rec --> ebu",
        "    rec --> up",
    ]


def recorded_sentence(ident: Identification) -> str:
    """The sentence every export adds for searches run on the databases' own sites (#1056), so
    the report, the appendix and the checklists agree with the flow diagram; ``""`` without
    any."""
    if not ident.recorded:
        return ""
    total = sum(r.records for r in ident.recorded)
    each = "; ".join(f"{r.source} {r.records}" for r in ident.recorded)
    return (
        f"Searched on the databases' own sites: {total} records retrieved ({each}), of which "
        f"{ident.excluded_before_upload} were excluded before upload (screened on the database "
        "site); the papers found were uploaded."
    )


def _more_uploaded(recorded: int, uploaded: int) -> str:
    """The sentence under a diagram whose uploads outnumber the recorded searches' records
    (#1056): ``""`` unless they do."""
    if uploaded <= recorded:
        return ""
    return (
        f"More papers were uploaded ({uploaded}) than the recorded searches retrieved "
        f"({recorded}): some were found another way, so no record is counted as excluded before "
        "upload."
    )
