"""The PRISMA-ScR checklist, filled in from the project (H4-8).

A scoping review reports against PRISMA-ScR (DECISIONS 2026-10-18). :func:`prisma_scr_checklist`
goes through its 22 items in order and, for each, says what the project recorded and which file
holds the detail, or that nothing was recorded, so the person can see what is left to write.
"Reported" means the project holds the facts, not that the paper already says them.

Items are named by their section names only; the checklist's own wording is not copied in. A
systematic or rapid review gets a note instead of items: their checklists (PRISMA 2020 with
PRISMA-S, PRISMA-RR) are not implemented yet, and a scoping checklist would be a false one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.amend import Amendment, amendments
from literate.core.answers import final_answers
from literate.core.calibration import CalibrationReport, calibration_report
from literate.core.prisma import Prisma, prisma
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.review_types import ReviewSettings
from literate.core.store import ProjectStore
from literate.export.strategy import NOT_RUN, SearchStrategy, search_strategy
from literate.export.tables import table

CHECKLIST_MD = "prisma_scr_checklist.md"
CHECKLIST_CSV = "prisma_scr_checklist.csv"
CHECKLIST_COLUMNS = ("item", "section", "topic", "status", "recorded", "where")
SCOPING_CHECKLIST = "PRISMA-ScR"

Status = Literal["reported", "partly", "not reported"]
NOT_REPORTED: Status = "not reported"

ITEMS: tuple[tuple[str, str], ...] = (
    ("Title", "Title"),
    ("Abstract", "Structured summary"),
    ("Introduction", "Rationale"),
    ("Introduction", "Objectives"),
    ("Methods", "Protocol and registration"),
    ("Methods", "Eligibility criteria"),
    ("Methods", "Information sources"),
    ("Methods", "Search"),
    ("Methods", "Selection of sources of evidence"),
    ("Methods", "Data charting process"),
    ("Methods", "Data items"),
    ("Methods", "Critical appraisal of individual sources of evidence"),
    ("Methods", "Synthesis of results"),
    ("Results", "Selection of sources of evidence"),
    ("Results", "Characteristics of sources of evidence"),
    ("Results", "Critical appraisal within sources of evidence"),
    ("Results", "Results of individual sources of evidence"),
    ("Results", "Synthesis of results"),
    ("Discussion", "Summary of evidence"),
    ("Discussion", "Limitations"),
    ("Discussion", "Conclusions"),
    ("Funding", "Funding"),
)
"""The 22 PRISMA-ScR items in order: (section, topic)."""


class ChecklistItem(BaseModel):
    """One checklist item and what the project holds for it."""

    model_config = ConfigDict(frozen=True)

    number: int
    section: str
    topic: str
    status: Status
    recorded: str
    """What the project recorded for this item, or what is left for the person."""
    where: tuple[str, ...] = ()
    """The files (under ``reports/``) or records that hold the detail."""


class Checklist(BaseModel):
    """The checklist for a review: its items, or a note when its type has none yet."""

    model_config = ConfigDict(frozen=True)

    name: str
    review_type: str
    items: tuple[ChecklistItem, ...] = ()
    note: str | None = None


class _Facts(BaseModel):
    """What the items are filled from, read once."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    title: str
    settings: ReviewSettings
    protocol_version: int
    protocol: Protocol | None
    amendments: tuple[Amendment, ...]
    strategy: SearchStrategy
    counts: Prisma
    calibration: CalibrationReport | None
    answers_by: tuple[int, int]
    """(answers from people, answers from the agent) among the final answers."""
    report: str | None
    """The newest report file's name, when one is written."""


def prisma_scr_checklist(store: ProjectStore) -> Checklist:
    """The checklist of ``store``'s review, each item filled from what the project recorded."""
    settings = store.settings
    if settings.reporting_checklist != SCOPING_CHECKLIST:
        return Checklist(
            name=settings.reporting_checklist,
            review_type=store.meta.review_type,
            note=(
                f"This is a {store.meta.review_type} review, reported against "
                f"{settings.reporting_checklist}. That checklist is not implemented yet, so no "
                "items are listed; the PRISMA-ScR checklist is for scoping reviews only."
            ),
        )
    facts = _facts(store)
    rows = [_item(i, facts) for i in range(1, len(ITEMS) + 1)]
    return Checklist(name=SCOPING_CHECKLIST, review_type=store.meta.review_type, items=tuple(rows))


def _facts(store: ProjectStore) -> _Facts:
    version = store.meta.protocol_version
    protocol = protocol_from_yaml(store.read_version("protocol", version)) if version >= 1 else None
    counts = prisma(store)
    final = final_answers(store)
    sources = [a.source for row in final.values() for a in row.values()]
    reports = store.list_versions("report")
    return _Facts(
        title=store.meta.name,
        settings=store.settings,
        protocol_version=version,
        protocol=protocol,
        amendments=tuple(amendments(store)),
        strategy=search_strategy(store),
        counts=counts,
        calibration=calibration_report(store) if counts.screening.screened else None,
        answers_by=(sources.count("person"), sources.count("agent")),
        report=f"report.v{reports[-1]:03d}.md" if reports else None,
    )


def _item(number: int, f: _Facts) -> ChecklistItem:
    section, topic = ITEMS[number - 1]
    status, recorded, where = _FILL[number](f)
    return ChecklistItem(
        number=number,
        section=section,
        topic=topic,
        status=status,
        recorded=recorded,
        where=tuple(where),
    )


_Filled = tuple[Status, str, list[str]]


def _yours(what: str) -> _Filled:
    return NOT_REPORTED, f"Not recorded by the project: {what}", []


def _authors(what: str) -> Callable[[_Facts], _Filled]:
    def fill(_: _Facts) -> _Filled:
        return _yours(what)

    return fill


def _title(f: _Facts) -> _Filled:
    return _yours(
        f"the project is called {f.title!r}; the title should say it is a scoping review."
    )


def _protocol_file(f: _Facts) -> list[str]:
    return [f"questions.v{f.protocol_version:03d}.yaml"]


def _objectives(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    text = f"Review question: {f.protocol.review_question}"
    if f.protocol.research_questions:
        rqs = "; ".join(f"{r.id}: {r.text}" for r in f.protocol.research_questions)
        text += f" Research questions: {rqs}"
    return "reported", text, _protocol_file(f)


def _registration(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    text = f"Protocol v{f.protocol_version} is the adopted version."
    if f.amendments:
        changes = "; ".join(
            f"v{a.from_version} to v{a.version} by {a.by}: {a.reason}" for a in f.amendments
        )
        text += f" Amendments: {changes}"
    else:
        text += " It was not amended."
    text += " Registration is not recorded: add the registry and number if it was registered."
    return "partly", text, _protocol_file(f)


def _eligibility(f: _Facts) -> _Filled:
    if f.protocol is None or not (f.protocol.inclusion or f.protocol.exclusion):
        return _yours("no eligibility criteria have been adopted yet.")
    criteria = [*f.protocol.inclusion, *f.protocol.exclusion]
    return (
        "reported",
        "; ".join(f"{c.id}: {c.text.rstrip('.')}" for c in criteria),
        _protocol_file(f),
    )


def _sources(f: _Facts) -> _Filled:
    parts: list[str] = []
    for plan in f.strategy.plans:
        ran = [s for s in plan.searches if s.status == "ok"]
        names = ", ".join(f"{s.database} ({s.time:%Y-%m-%d})" for s in ran if s.time is not None)
        if names:
            parts.append(f"Databases searched (plan v{plan.plan_version}): {names}.")
    lookups = sorted(
        {lk.database for c in f.strategy.citation_searches for lk in c.lookups if lk.ok}
    )
    if lookups:
        rounds = len(f.strategy.citation_searches)
        parts.append(f"Citation searching in {', '.join(lookups)} ({rounds} round(s)).")
    uploads = f.strategy.identification.records_from_uploads
    if uploads:
        parts.append(f"Papers uploaded by hand: {uploads}.")
    if not parts:
        return _yours("no database was searched and no paper was uploaded.")
    return "reported", " ".join(parts), ["search_strategy.md", "search_strategy.csv"]


def _search(f: _Facts) -> _Filled:
    searches = [s for plan in f.strategy.plans for s in plan.searches]
    ran = [s for s in searches if s.status == "ok"]
    if not ran:
        return _yours("no database search ran.")
    status: Status = "reported" if len(ran) == len(searches) else "partly"
    text = f"The exact query for each of {len(searches)} planned database searches"
    text += f" ({len(ran)} ran), with dates, limits and counts."
    return status, text, ["search_strategy.md", "search_strategy.csv"]


def _selection(f: _Facts) -> _Filled:
    s = f.settings
    text = (
        f"{s.reviewers} reviewer(s) per paper; an agent screened against the criteria "
        f"({'it may' if s.agent_may_exclude_alone else 'it may not'} exclude a paper alone); "
        f"people check {_checked(s)}."
    )
    cal = f.calibration
    if cal is not None and cal.n:
        kappa = "undefined" if cal.kappa is None else f"{cal.kappa:.2f}"
        agree = 0.0 if cal.agreement is None else cal.agreement
        text += (
            f" Calibration on {cal.n} of {len(cal.sample)} papers: agreement {agree:.0%}, "
            f"Cohen's kappa {kappa}."
        )
    elif s.calibration_size:
        text += f" Calibration sample: {s.calibration_size} papers, not yet labelled."
    if not f.counts.screening.screened:
        return "partly", text + " No paper has been screened yet.", []
    return "reported", text, ["screening.csv"]


def _checked(settings: ReviewSettings) -> str:
    checks = settings.checks
    if checks.mode == "all":
        return "every decision"
    if checks.mode == "unsure_and_includes":
        return "every include and unsure decision"
    return f"a random {checks.fraction:.0%} of decisions"


def _charting(f: _Facts) -> _Filled:
    people, agent = f.answers_by
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    text = (
        "An agent answered each extract question for each included paper, quoting the text "
        "and page it relied on; people can check and correct each answer."
    )
    if people + agent == 0:
        return "partly", text + " No answer has been recorded yet.", []
    text += f" Final answers: {people} from people, {agent} from the agent."
    return "reported", text, ["charting.csv"]


def _data_items(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    items = "; ".join(f"{q.id}: {q.text} ({q.answer_type})" for q in f.protocol.extract_questions)
    return "reported", items, _protocol_file(f)


def _appraisal(f: _Facts) -> _Filled:
    if not f.settings.quality_scoring:
        text = "Not done: this review's settings have no quality appraisal. Say so in the paper."
        return "reported", text, []
    return _yours("quality appraisal is not implemented yet.")


def _synthesis_method(f: _Facts) -> _Filled:
    if f.report is None:
        return _yours("no report has been written yet.")
    text = (
        "An agent summarised the answers to each question into themes, gaps and "
        "contradictions, each citing its papers."
    )
    return "reported", text, [f.report]


def _selection_results(f: _Facts) -> _Filled:
    ident, screen, inc = f.counts.identification, f.counts.screening, f.counts.inclusion
    found = (
        ident.records_from_databases
        + ident.records_from_uploads
        + ident.records_from_citation_searching
    )
    if not found:
        return _yours("no records have been identified yet.")
    text = (
        f"Records from databases: {ident.records_from_databases}; uploaded: "
        f"{ident.records_from_uploads}; from citation searching: "
        f"{ident.records_from_citation_searching}; duplicates removed: "
        f"{ident.duplicates_removed}. Screened: {screen.screened}; excluded: {screen.excluded}"
    )
    if screen.excluded_by_criterion:
        reasons = ", ".join(f"{c} {n}" for c, n in screen.excluded_by_criterion.items())
        text += f" ({reasons})"
    text += f"; included: {inc.included}."
    status: Status = "reported" if screen.screened else "partly"
    return status, text, ["prisma.json", "prisma.md"]


def _characteristics(f: _Facts) -> _Filled:
    n = f.counts.inclusion.with_answers
    if not n:
        return _yours("no included paper has all its answers yet.")
    text = f"The charted answers for {n} of {f.counts.inclusion.included} included papers."
    return "reported", text, ["charting.csv"]


def _results(f: _Facts) -> _Filled:
    status, text, where = _characteristics(f)
    if status == NOT_REPORTED:
        return status, text, where
    text = text.replace("The charted answers", "Each paper's answers with its quote and page")
    return status, text, [*where, *([f.report] if f.report else [])]


def _synthesis(f: _Facts) -> _Filled:
    if f.report is None:
        return _yours("no report has been written yet.")
    return "reported", "The findings for each question, with citations.", [f.report]


def _summary(f: _Facts) -> _Filled:
    if f.report is None:
        return _yours("no report has been written yet.")
    text = "The report's overview is a starting point; the discussion is the authors'."
    return "partly", text, [f.report]


def _limitations(f: _Facts) -> _Filled:
    notes: list[str] = []
    for plan in f.strategy.plans:
        if plan.plan_missing:
            notes.append(f"query plan v{plan.plan_version} file is missing")
        for s in plan.searches:
            if s.status != "ok":
                why = "" if s.status == NOT_RUN or not s.reason else f": {s.reason}"
                notes.append(f"{s.database} search {s.status}{why}")
    for c in f.strategy.citation_searches:
        if c.draft_missing:
            notes.append(f"snowball v{c.snowball_version} draft could not be read")
        if c.unreadable_runs:
            notes.append(
                f"{c.unreadable_runs} lookup run(s) of snowball v{c.snowball_version} could not "
                "be read"
            )
        for lk in c.lookups:
            if lk.failed or lk.skipped:
                notes.append(
                    f"{lk.database} {lk.direction} lookups in snowball v{c.snowball_version}: "
                    f"{lk.failed} failed, {lk.skipped} skipped"
                )
    if f.counts.inclusion.not_retrieved:
        notes.append(f"{f.counts.inclusion.not_retrieved} included papers have no full text")
    unchecked = f.counts.screening.agent_screened_unchecked
    if unchecked:
        notes.append(f"{unchecked} papers were screened by the agent with no person's check")
    if not notes:
        return _yours("the limitations are the authors' to write.")
    text = "Starting points from the project: " + "; ".join(notes) + "."
    return "partly", text, ["search_strategy.md", "prisma.json"]


_FILL: dict[int, Callable[[_Facts], _Filled]] = {
    1: _title,
    2: _authors("the structured summary is the authors' to write."),
    3: _authors("the rationale is the authors' to write."),
    4: _objectives,
    5: _registration,
    6: _eligibility,
    7: _sources,
    8: _search,
    9: _selection,
    10: _charting,
    11: _data_items,
    12: _appraisal,
    13: _synthesis_method,
    14: _selection_results,
    15: _characteristics,
    16: _appraisal,
    17: _results,
    18: _synthesis,
    19: _summary,
    20: _limitations,
    21: _authors("the conclusions are the authors' to write."),
    22: _authors("the sources of funding are the authors' to report."),
}


def checklist_md(checklist: Checklist) -> str:
    """The checklist as a Markdown table for the person writing the paper."""
    lines = [f"# {checklist.name} checklist", ""]
    if checklist.note:
        return "\n".join([*lines, checklist.note, ""])
    lines += [
        'What this project recorded for each item. "Reported" means the project holds the '
        'facts, not that the paper says them yet; "not reported" items are left to write.',
        "",
        "| # | Section | Topic | Status | What the project recorded | Where |",
        "|---|---|---|---|---|---|",
    ]
    for item in checklist.items:
        cells = [
            str(item.number),
            item.section,
            item.topic,
            item.status,
            item.recorded,
            ", ".join(item.where),
        ]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def checklist_csv(checklist: Checklist) -> str:
    """The checklist as CSV, one row per item (just the header when the type has no items)."""
    rows = [
        [
            str(i.number),
            i.section,
            i.topic,
            i.status,
            " ".join(i.recorded.split()),
            "; ".join(i.where),
        ]
        for i in checklist.items
    ]
    return table(CHECKLIST_COLUMNS, rows)


def export_checklist(store: ProjectStore) -> list[str]:
    """Write the checklist (Markdown and CSV) under ``reports/``; returns the file names."""
    checklist = prisma_scr_checklist(store)
    store.write_report_artifact(CHECKLIST_MD, checklist_md(checklist))
    store.write_report_artifact(CHECKLIST_CSV, checklist_csv(checklist))
    return [CHECKLIST_MD, CHECKLIST_CSV]
