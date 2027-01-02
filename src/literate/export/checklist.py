"""The PRISMA-ScR checklist, filled in from the project (H4-8).

A scoping review reports against PRISMA-ScR (DECISIONS 2026-10-18). :func:`prisma_scr_checklist`
goes through its 22 items in order and, for each, says what the project recorded and which file
holds the detail, or that nothing was recorded, so the person can see what is left to write.
"Reported" means the project holds the facts, not that the paper already says them.

Items are named by their section names only; the checklist's own wording is not copied in. A
systematic or rapid review gets a note instead of items: a scoping checklist would be a false
one. A review reported against PRISMA 2020 gets its own checklist from
:mod:`literate.export.prisma2020` (H8-7b); PRISMA-RR is not implemented yet.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.amend import Amendment, amendments
from literate.core.answers import final_answers
from literate.core.calibration import CalibrationReport, calibration_report
from literate.core.dual import screeners_text
from literate.core.holdout import KAPPA_THRESHOLD, Check, checks
from literate.core.prisma import Prisma, prisma, recorded_sentence
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.review_types import ReviewSettings
from literate.core.store_api import Store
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
    """The files that hold the detail: names under ``reports/``, or a project path such as
    ``protocol/questions.v001.yaml``."""


class Checklist(BaseModel):
    """The checklist for a review: its items, or a note when its type has none yet."""

    model_config = ConfigDict(frozen=True)

    name: str
    review_type: str
    items: tuple[ChecklistItem, ...] = ()
    note: str | None = None


class _Facts(BaseModel):
    """What the items are filled from, read once."""

    model_config = ConfigDict(frozen=True)

    title: str
    settings: ReviewSettings
    protocol_version: int
    protocol: Protocol | None
    amendments: tuple[Amendment, ...]
    strategy: SearchStrategy
    counts: Prisma
    calibration: CalibrationReport | None
    checks: tuple[Check, ...] = ()
    """The blind checks under the current criteria (H3-6)."""
    answers_by: tuple[int, int]
    """(answers from people, answers from the agent) among the final answers."""
    report: str | None
    """The newest report file's name, when one is written."""
    signed_off: bool
    """Whether the review is past its last checkpoint, so the newest report is signed off."""


def prisma_scr_checklist(store: Store) -> Checklist:
    """The checklist of ``store``'s review, each item filled from what the project recorded.

    Both the review type and its settings must be scoping: the type is what the paper says it is,
    and the settings say which checklist it reports against. Any other pair gets a note.
    """
    meta, settings = store.meta, store.settings
    if meta.review_type != "scoping" or settings.reporting_checklist != SCOPING_CHECKLIST:
        return Checklist(
            name=settings.reporting_checklist,
            review_type=meta.review_type,
            note=_mismatch(meta.review_type, meta.settings_bundle, settings.reporting_checklist),
        )
    facts = _facts(store)
    rows = [_item(i, facts) for i in range(1, len(ITEMS) + 1)]
    return Checklist(name=SCOPING_CHECKLIST, review_type=meta.review_type, items=tuple(rows))


def _mismatch(review_type: str, bundle: str, checklist: str) -> str:
    said = (
        f"This {review_type} review uses the {bundle} settings, which report against {checklist}."
    )
    if checklist == SCOPING_CHECKLIST:
        return (
            f"{said} Its items are filled only for a scoping review, and the paper will report a "
            f"{review_type} review, so no items are listed: change the review type or the settings."
        )
    if checklist == "PRISMA-2020+PRISMA-S":
        return (
            f"{said} Its checklist is prisma_2020_checklist.md; the PRISMA-ScR checklist is only "
            "for a scoping review with scoping settings, so no items are listed."
        )
    return (
        f"{said} That checklist is not implemented yet; the PRISMA-ScR checklist is only for a "
        "scoping review with scoping settings, so no items are listed."
    )


def _facts(store: Store) -> _Facts:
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
        checks=tuple(checks(store)),
        answers_by=(sources.count("person"), sources.count("agent")),
        report=f"report.v{reports[-1]:03d}.md" if reports else None,
        signed_off=store.meta.current_stage == "done",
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
    return [f"protocol/questions.v{f.protocol_version:03d}.yaml"]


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


def _lost(f: _Facts) -> list[str]:
    """A sentence per merged plan whose file and runs are both gone."""
    return [
        f"Query plan v{p.plan_version}'s results were merged, but its file and runs could not be "
        "read."
        for p in f.strategy.plans
        if p.plan_missing and not p.searches
    ]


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
    cited = f.strategy.identification.records_from_citation_searching
    if lookups:
        rounds = sum(1 for c in f.strategy.citation_searches if any(lk.ok for lk in c.lookups))
        parts.append(f"Citation searching in {', '.join(lookups)} ({rounds} round(s)).")
    elif cited:
        parts.append(f"Citation searching added {cited} records (its lookups could not be read).")
    if f.strategy.recorded:
        names = ", ".join(
            f"{r.database} ({r.search_date.isoformat() if r.search_date else 'date not recorded'})"
            for r in f.strategy.recorded
        )
        parts.append(f"Databases searched on their own sites: {names}.")
    if f.strategy.recorded_unreadable:
        parts.append(f"The latest query plan could not be read: {f.strategy.recorded_unreadable}.")
    uploads = f.strategy.identification.records_from_uploads
    if uploads:
        parts.append(f"Papers uploaded by hand: {uploads}.")
    lost = _lost(f)
    if not parts and not lost:
        return _yours("no search results have been approved and merged, and no paper was uploaded.")
    undated = any(r.search_date is None for r in f.strategy.recorded)
    status: Status = "partly" if lost or undated or f.strategy.recorded_unreadable else "reported"
    return status, " ".join([*parts, *lost]), ["search_strategy.md", "search_strategy.csv"]


def _search(f: _Facts) -> _Filled:
    searches = [s for plan in f.strategy.plans for s in plan.searches]
    ran = [s for s in searches if s.status == "ok"]
    lost = _lost(f)
    files = ["search_strategy.md", "search_strategy.csv"]
    recorded = f.strategy.recorded  # searches the person ran and recorded (#1047, #1051)
    said: list[str] = []
    whole = not lost
    if ran or (searches and recorded):
        said.append(
            f"The exact query for each of {len(searches)} planned database searches"
            f" ({len(ran)} ran), with dates, limits and counts."
        )
        whole = whole and len(ran) == len(searches)
    if recorded:
        dated = sum(1 for r in recorded if r.search_date)  # an import's date counts (#1051)
        said.append(
            f"The exact query of each of {len(recorded)} database searches run on the "
            f"databases' own sites, with the records each retrieved; {dated} with a date."
        )
        whole = whole and dated == len(recorded)
    if f.strategy.recorded_unreadable:
        said.append(f"The latest query plan could not be read: {f.strategy.recorded_unreadable}.")
        whole = False
    if not said:
        if lost:
            return "partly", " ".join(lost), files
        return _yours("no search results have been approved and merged yet.")
    return ("reported" if whole else "partly"), " ".join([*said, *lost]), files


def _selection(f: _Facts) -> _Filled:
    s, screen = f.settings, f.counts.screening
    who = screeners_text(s.reviewers)  # PRISMA-ScR reviews have one reviewer: no guide claim
    text = (
        f"{who} Settings: the agent screens against the criteria but "
        f"{'may' if s.agent_may_exclude_alone else 'may not'} exclude a paper alone; people must "
        f"check {_checked(s)}."
    )
    if not screen.screened:
        return "partly", text + " No paper has been screened yet.", []
    text += (
        f" Screened: {screen.agent_screened_person_checked} by the agent and checked by a person, "
        f"{screen.agent_screened_unchecked} by the agent alone, {screen.people_only} by people "
        "only."
    )
    cal = f.calibration
    if cal is not None and cal.n:
        kappa = "undefined" if cal.kappa is None else f"{cal.kappa:.2f}"
        agree = 0.0 if cal.agreement is None else cal.agreement
        text += (
            f" Calibration on {cal.n} of {len(cal.sample)} papers: agreement {agree:.0%}, "
            f"Cohen's kappa {kappa}."
        )
    elif cal is not None and cal.labelled:
        text += (
            f" Calibration sample: people labelled {len(cal.labelled)} of {len(cal.sample)} "
            "papers; the agent did not screen them, so agreement was not measured."
        )
    elif cal is not None and cal.sample:
        text += f" Calibration sample: {len(cal.sample)} papers, not yet labelled."
    text += _checks_text(f.checks)
    if screen.awaiting:
        return "partly", text + f" {screen.awaiting} papers are still to screen.", ["screening.csv"]
    return "reported", text, ["screening.csv"]


def _checks_text(done: tuple[Check, ...]) -> str:
    """The blind checks (H3-6): each one's agreement and kappa, and how it ended."""
    text = ""
    for number, check in enumerate(done, start=1):
        kappa = "undefined" if check.kappa is None else f"{check.kappa:.2f}"
        agree = 0.0 if check.agreement is None else check.agreement
        label = "Blind check" if len(done) == 1 else f"Blind check {number}"
        text += (
            f" {label} on {check.n} papers labelled before the agent screened them: agreement "
            f"{agree:.0%}, Cohen's kappa {kappa}"
        )
        if check.passed:
            text += f", at or above {KAPPA_THRESHOLD}, so the agent screened the rest."
        elif check.accepted is not None:
            text += (
                f", below {KAPPA_THRESHOLD}; the reviewers went ahead with the agent: "
                f"{check.accepted}"
            )
            text += "" if check.accepted.endswith(".") else "."
        else:
            text += f", below {KAPPA_THRESHOLD}."
    return text


def _checked(settings: ReviewSettings) -> str:
    checks = settings.checks
    if checks.mode == "all":
        return "every decision"
    if checks.mode == "unsure_and_includes":
        return "every include and unsure decision"
    return f"a random {checks.fraction:.0%} of decisions"


def _charting(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    people, agent = f.answers_by
    if people + agent == 0:
        text = (
            "No answer has been recorded yet. An agent may answer each extract question, quoting "
            "the text and page it relied on, and people may answer or correct any answer."
        )
        return "partly", text, []
    if agent == 0:
        text = f"People answered the extract questions ({people} final answers)."
    elif people == 0:
        text = (
            "An agent answered the extract questions, quoting the text and page it relied on; "
            f"no person changed an answer ({agent} final answers)."
        )
    else:
        text = (
            "An agent answered the extract questions, quoting the text and page it relied on; "
            f"people answered or corrected some. Final answers: {people} from people, {agent} "
            "from the agent."
        )
    inc = f.counts.inclusion
    if inc.with_answers < inc.included:
        text += f" {inc.included - inc.with_answers} included papers are not fully charted yet."
        return "partly", text, ["charting.csv"]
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
    return _report_status(f), _report_note(f, text), [f.report]


def _report_status(f: _Facts) -> Status:
    return "reported" if f.signed_off else "partly"


def _report_note(f: _Facts, text: str) -> str:
    return text if f.signed_off else text + " The report is not signed off yet."


def _selection_results(f: _Facts) -> _Filled:
    ident, screen, inc = f.counts.identification, f.counts.screening, f.counts.inclusion
    found = (
        ident.records_from_databases
        + sum(r.records for r in ident.recorded)
        + ident.records_from_uploads
        + ident.records_from_citation_searching
    )
    if not found and not screen.screened:
        return _yours("no records have been identified yet.")
    text = (
        f"Records from databases: {ident.records_from_databases}; uploaded: "
        f"{ident.records_from_uploads}; from citation searching: "
        f"{ident.records_from_citation_searching}; duplicates removed: "
        f"{ident.duplicates_removed}. Screened: {screen.screened}; excluded: {screen.excluded}"
    )
    if ident.recorded:  # searches run on the databases' own sites (#1056)
        text = f"{recorded_sentence(ident)} {text}"
    if screen.excluded_by_criterion:
        reasons = ", ".join(f"{c} {n}" for c, n in screen.excluded_by_criterion.items())
        text += f" ({reasons})"
    text += (
        f"; unsure: {screen.unsure}; still to screen: {screen.awaiting}; included: {inc.included}."
    )
    status: Status = "reported" if screen.screened and not screen.awaiting else "partly"
    return status, text, ["prisma.json", "prisma.md"]


def _characteristics(f: _Facts) -> _Filled:
    n = f.counts.inclusion.with_answers
    if not n:
        return _yours("no included paper has all its answers yet.")
    included = f.counts.inclusion.included
    text = f"The charted answers for {n} of {included} included papers."
    return ("reported" if n >= included else "partly"), text, ["charting.csv"]


def _results(f: _Facts) -> _Filled:
    status, text, where = _characteristics(f)
    if status == NOT_REPORTED:
        return status, text, where
    text = text.replace("The charted answers", "Each paper's answers with its quote and page")
    return status, text, [*where, *([f.report] if f.report else [])]


def _synthesis(f: _Facts) -> _Filled:
    if f.report is None:
        return _yours("no report has been written yet.")
    text = "The findings for each question, with citations."
    return _report_status(f), _report_note(f, text), [f.report]


def _summary(f: _Facts) -> _Filled:
    if f.report is None:
        return _yours("no report has been written yet.")
    text = (
        "Not recorded by the project: the summary is the authors' to write; the report's "
        "overview is a starting point."
    )
    return NOT_REPORTED, text, [f.report]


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
                why = "; ".join(f"{reason} ({n})" for reason, n in lk.reasons)
                notes.append(
                    f"{lk.database} {lk.direction} lookups in snowball v{c.snowball_version}: "
                    f"{lk.failed} failed, {lk.skipped} skipped" + (f" ({why})" if why else "")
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
    return " ".join(text.split()).replace("\\", "\\\\").replace("|", "\\|")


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


def export_checklist(store: Store) -> list[str]:
    """Write the checklist (Markdown and CSV) under ``reports/``; returns the file names."""
    checklist = prisma_scr_checklist(store)
    store.write_report_artifact(CHECKLIST_MD, checklist_md(checklist))
    store.write_report_artifact(CHECKLIST_CSV, checklist_csv(checklist))
    return [CHECKLIST_MD, CHECKLIST_CSV]
