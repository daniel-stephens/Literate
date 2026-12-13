"""PRISMA identification counts, computed from the log (SPEC §2 rule 3, backlog H2-5).

Nothing here is typed in by a person or a model. Every number comes from
``searches/<run_id>.json`` (the ``full`` runs of each plan whose results were approved and merged)
and from ``events.jsonl`` (``ingest.done`` for uploads, ``papers.merged`` for duplicates). Screening
and inclusion counts (:func:`prisma`) come from the final decision record (H3) and the final
answers (H4); :func:`render_prisma` draws them as a Mermaid flowchart (H4-4).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.answers import adopted_questions, final_answers
from literate.core.decisions import final_decisions, included_papers, latest_agent_decisions
from literate.core.flow import PAPERS_MERGED, plan_runs
from literate.core.store import ProjectStore, UnknownRecordError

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


def identification(store: ProjectStore) -> Identification:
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
    return Identification(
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


def prisma(store: ProjectStore) -> Prisma:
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


def render_prisma(counts: Prisma) -> str:
    """A PRISMA flow diagram as a Mermaid flowchart in Markdown; deterministic."""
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
    ]
    return "\n".join(lines) + "\n"
