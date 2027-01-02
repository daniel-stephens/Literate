"""The PRISMA 2020 checklist of a systematic review, filled in from the project (H8-7b, #387).

PRISMA 2020 (Page MJ, McKenzie JE, Bossuyt PM, et al. BMJ 2021;372:n71) has 27 items, several
with sub-items: 42 rows. :func:`prisma_2020_checklist` goes through them in order and says, for
each, what the project recorded and which file holds the detail, or that nothing was recorded.
"Reported" means the project holds the facts, not that the paper says them yet. A reviewer can
defend an honest gap; an invented entry cannot be defended.

Items are named by section and topic only, as the PRISMA-ScR checklist is
(:mod:`literate.export.checklist`); the checklist's own wording is not copied. Sub-item topics are
short labels of our own. The search itself is reported in detail against PRISMA-S (Rethlefsen ML,
Kirtley S, Waffenschmidt S, et al. Syst Rev 2021;10:39) in the search-strategy appendix.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict

from literate.core.amend import Amendment, amendments
from literate.core.answers import final_answers
from literate.core.appraisal import standing
from literate.core.decisions import FILTER, FULLTEXT, final_decisions, is_person
from literate.core.dual import screeners_text
from literate.core.guide import guide_was_adopted
from literate.core.models import Appraisal, ProjectMeta, SearchRun
from literate.core.prisma import Prisma2020, prisma_2020
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.recorded import RecordedSearch, recorded_searches
from literate.core.reporting import REPORTING_UPDATED
from literate.core.review_types import ReviewSettings
from literate.core.store_api import Store
from literate.export.checklist import CHECKLIST_COLUMNS, NOT_REPORTED, Status, _cell
from literate.export.tables import table

CHECKLIST_2020 = "PRISMA 2020"
CHECKLIST_2020_MD = "prisma_2020_checklist.md"
CHECKLIST_2020_CSV = "prisma_2020_checklist.csv"
PRISMA_2020_BUNDLE = "PRISMA-2020+PRISMA-S"
"""The ``reporting_checklist`` of settings that report against PRISMA 2020 and PRISMA-S."""
ABSTRACTS = "PRISMA 2020 for Abstracts (Page et al., BMJ 2021, table 2)"

ITEMS_2020: tuple[tuple[str, str, str], ...] = (
    ("1", "Title", "Title"),
    ("2", "Abstract", "Abstract"),
    ("3", "Introduction", "Rationale"),
    ("4", "Introduction", "Objectives"),
    ("5", "Methods", "Eligibility criteria"),
    ("6", "Methods", "Information sources"),
    ("7", "Methods", "Search strategy"),
    ("8", "Methods", "Selection process"),
    ("9", "Methods", "Data collection process"),
    ("10a", "Methods", "Data items: outcomes"),
    ("10b", "Methods", "Data items: other variables"),
    ("11", "Methods", "Study risk of bias assessment"),
    ("12", "Methods", "Effect measures"),
    ("13a", "Methods", "Synthesis methods: which studies in each synthesis"),
    ("13b", "Methods", "Synthesis methods: preparing the data"),
    ("13c", "Methods", "Synthesis methods: tabulating and displaying"),
    ("13d", "Methods", "Synthesis methods: the methods used"),
    ("13e", "Methods", "Synthesis methods: heterogeneity"),
    ("13f", "Methods", "Synthesis methods: sensitivity analyses"),
    ("14", "Methods", "Reporting bias assessment"),
    ("15", "Methods", "Certainty assessment"),
    ("16a", "Results", "Study selection: flow"),
    ("16b", "Results", "Study selection: near misses excluded"),
    ("17", "Results", "Study characteristics"),
    ("18", "Results", "Risk of bias in studies"),
    ("19", "Results", "Results of individual studies"),
    ("20a", "Results", "Results of syntheses: contributing studies"),
    ("20b", "Results", "Results of syntheses: each synthesis"),
    ("20c", "Results", "Results of syntheses: heterogeneity"),
    ("20d", "Results", "Results of syntheses: sensitivity"),
    ("21", "Results", "Reporting biases"),
    ("22", "Results", "Certainty of evidence"),
    ("23a", "Discussion", "Discussion: interpretation"),
    ("23b", "Discussion", "Discussion: limitations of the evidence"),
    ("23c", "Discussion", "Discussion: limitations of the review processes"),
    ("23d", "Discussion", "Discussion: implications"),
    ("24a", "Other information", "Registration and protocol: registration"),
    ("24b", "Other information", "Registration and protocol: access to the protocol"),
    ("24c", "Other information", "Registration and protocol: amendments"),
    ("25", "Other information", "Support"),
    ("26", "Other information", "Competing interests"),
    ("27", "Other information", "Availability of data, code and other materials"),
)
"""The PRISMA 2020 items and sub-items in order: (item, section, topic)."""


class Item2020(BaseModel):
    """One PRISMA 2020 item or sub-item and what the project holds for it."""

    model_config = ConfigDict(frozen=True)

    item: str
    """The item number, with its sub-item letter (``10a``)."""
    section: str
    topic: str
    status: Status
    recorded: str
    where: tuple[str, ...] = ()
    """The files that hold the detail: names under ``reports/`` or project paths."""


class Checklist2020(BaseModel):
    """The PRISMA 2020 checklist of a systematic review."""

    model_config = ConfigDict(frozen=True)

    name: str = CHECKLIST_2020
    review_type: str
    items: tuple[Item2020, ...]


class _Facts(BaseModel):
    """What the items are filled from, read once."""

    model_config = ConfigDict(frozen=True)

    meta: ProjectMeta
    settings: ReviewSettings
    guide_adopted: bool = False
    """A screening guide was adopted at some point (#444)."""
    protocol: Protocol | None
    amendments: tuple[Amendment, ...]
    imports: tuple[SearchRun, ...]
    recorded: tuple[RecordedSearch, ...] = ()
    recorded_unreadable: str | None = None
    recorded_also_imported: tuple[RecordedSearch, ...] = ()
    """Recorded searches an import reports, whose recorded count differs from its file's."""
    """Why the latest query-help plan could not be read, when it could not (#1051)."""
    """Searches the person ran on each database's site, with the records retrieved (#1047)."""
    flow: Prisma2020
    screeners: dict[str, tuple[int, int, int, int]]
    """Per screening stage: (people's screen decisions, of them blind, adjudications, agent's)."""
    unsure_went_on: int
    """Records whose final title/abstract decision is ``unsure``: they go on to full text (C3)."""
    answers_by: tuple[int, int]
    appraised: tuple[str, ...]
    """Study ids with at least one appraisal record."""
    tool: tuple[str, str] | None
    """(tool, version) of the newest appraisal record."""
    synthesis_plan: int | None
    certainty: int | None
    report: str | None
    not_registered_by: str | None = None
    """Who last recorded that the review is not registered (#747)."""


def prisma_2020_checklist(store: Store) -> Checklist2020:
    """The PRISMA 2020 checklist of ``store``'s review, each item filled from the store."""
    facts = _facts(store)
    items = []
    for number, section, topic in ITEMS_2020:
        status, recorded, where = _FILL[number](facts)
        items.append(
            Item2020(
                item=number,
                section=section,
                topic=topic,
                status=status,
                recorded=recorded,
                where=tuple(where),
            )
        )
    return Checklist2020(review_type=store.meta.review_type, items=tuple(items))


def _facts(store: Store) -> _Facts:
    version = store.meta.protocol_version
    protocol = protocol_from_yaml(store.read_version("protocol", version)) if version >= 1 else None
    runs = (store.read_search_run(r) for r in store.list_search_runs())
    screeners: dict[str, tuple[int, int, int, int]] = {}
    decisions = store.read("decisions")
    for stage in (FILTER, FULLTEXT):
        mine = [d for d in decisions if d.stage == stage]
        people = [d for d in mine if is_person(d.by) and d.role == "screen"]
        screeners[stage] = (
            len(people),
            sum(1 for d in people if d.blind),
            sum(1 for d in mine if d.role == "adjudicate"),
            sum(1 for d in mine if not is_person(d.by)),
        )
    sources = [a.source for row in final_answers(store).values() for a in row.values()]
    appraisals: list[Appraisal] = standing(store)  # not judgements a relink left behind (#772)
    plans = store.list_versions("synthesis_plan")
    certainty = store.list_versions("certainty")
    reports = store.list_versions("report")
    recorded_found, recorded_unreadable = recorded_searches(store)
    return _Facts(
        meta=store.meta,
        settings=store.settings,
        guide_adopted=guide_was_adopted(store),
        protocol=protocol,
        amendments=tuple(amendments(store)),
        imports=tuple(r for r in runs if r.kind == "import"),
        # a recorded search whose export was also imported is reported by the import (#1051)
        recorded=tuple(r for r in recorded_found if not r.imported),
        recorded_unreadable=recorded_unreadable,
        recorded_also_imported=tuple(
            r for r in recorded_found if r.imported and r.retrieved != r.import_records
        ),
        flow=prisma_2020(store),
        screeners=screeners,
        unsure_went_on=sum(
            1 for d in final_decisions(store, FILTER).values() if d.decision.decision == "unsure"
        ),
        answers_by=(sources.count("person"), sources.count("agent")),
        appraised=tuple(dict.fromkeys(a.study_id for a in appraisals)),
        tool=(appraisals[-1].tool, appraisals[-1].tool_version) if appraisals else None,
        synthesis_plan=plans[-1] if plans else None,
        certainty=certainty[-1] if certainty else None,
        report=f"report.v{reports[-1]:03d}.md" if reports else None,
        not_registered_by=next(
            (
                e.by
                for e in reversed(store.read("events"))
                if e.kind == REPORTING_UPDATED and "not_registered" in e.data.get("changed", [])
            ),
            None,
        ),
    )


_Filled = tuple[Status, str, list[str]]


def _yours(what: str) -> _Filled:
    return NOT_REPORTED, f"Not recorded by the project: {what}", []


def _authors(what: str) -> Callable[[_Facts], _Filled]:
    def fill(_: _Facts) -> _Filled:
        return _yours(what)

    return fill


def _protocol_file(f: _Facts) -> list[str]:
    return [f"protocol/questions.v{f.meta.protocol_version:03d}.yaml"]


def _title(f: _Facts) -> _Filled:
    return _yours(
        f"the project is called {f.meta.name!r}; the title should say it is a systematic review."
    )


def _abstract(_: _Facts) -> _Filled:
    return _yours(f"the abstract is the authors' to write; report it against {ABSTRACTS}.")


def _objectives(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    return "reported", f"Review question: {f.protocol.review_question}", _protocol_file(f)


def _eligibility(f: _Facts) -> _Filled:
    if f.protocol is None or not (f.protocol.inclusion or f.protocol.exclusion):
        return _yours("no eligibility criteria have been adopted yet.")
    criteria = [*f.protocol.inclusion, *f.protocol.exclusion]
    text = "; ".join(f"{c.id}: {c.text.rstrip('.')}" for c in criteria)
    text += ". A full-text exclusion names one reason: the first criterion that applies, in order."
    return "reported", text, _protocol_file(f)


STRATEGY = ["search_strategy.md", "search_strategy.csv"]


def _sources(f: _Facts) -> _Filled:
    parts = [
        f"{r.database} ({r.source_type or 'source type not recorded'}"
        + (f", via {r.platform}" if r.platform else "")
        + (f", searched {r.searched_on:%Y-%m-%d}" if r.searched_on else ", date not recorded")
        + ")"
        for r in f.imports
    ]
    parts += [
        f"{r.database} ("
        + (f"searched {r.searched_on:%Y-%m-%d}" if r.searched_on else "date not recorded")
        + f", {r.retrieved} records retrieved)"
        for r in f.recorded
    ]
    text = "Sources searched: " + "; ".join(parts) + "." if parts else ""
    if f.recorded_also_imported:
        text += " Records retrieved, as recorded, where the export holds a different number: "
        text += "; ".join(
            f"{r.database} {r.retrieved} ({r.import_records} in the export)"
            for r in f.recorded_also_imported
        )
        text += "."
    if f.recorded_unreadable:
        text += f" The latest query plan could not be read: {f.recorded_unreadable}."
    flow = f.flow
    if flow.uploads_from_recorded_searches:  # the papers the recorded searches found (#1056)
        text += (
            f" Papers uploaded from the database searches: {flow.records_uploaded}; records "
            f"excluded before upload (screened on the database site): "
            f"{flow.excluded_before_upload}."
        )
    elif flow.records_uploaded:
        text += f" Papers uploaded by hand that matched no search: {flow.records_uploaded}."
    if flow.records_from_citation_searching:
        text += f" Citation searching added {flow.records_from_citation_searching} records."
    if not text:
        return _yours("no search export has been imported and no paper was uploaded.")
    dated = all(r.searched_on for r in f.imports) and all(r.searched_on for r in f.recorded)
    whole = parts and dated and not f.recorded_unreadable
    return ("reported" if whole else "partly"), text.strip(), STRATEGY


def _search(f: _Facts) -> _Filled:
    lost = (
        [f"The latest query plan could not be read: {f.recorded_unreadable}."]
        if f.recorded_unreadable
        else []
    )
    if not f.imports and not f.recorded:
        if lost:
            return "partly", lost[0], STRATEGY
        return _yours("no search was imported or recorded, so no search strategy is on record.")
    full = [r for r in f.imports if r.query.strip() and r.searched_on]
    dated = [r for r in f.recorded if r.searched_on]
    said = []
    if f.imports:
        said.append(
            f"The exact query, limits and filters of {len(f.imports)} imported search(es); "
            f"{len(full)} with query and date."
        )
    if f.recorded:
        said.append(
            f"The exact query of {len(f.recorded)} search(es) run on the databases' own sites, "
            f"with the records each retrieved; {len(dated)} with a date."
        )
    whole = len(full) == len(f.imports) and len(dated) == len(f.recorded) and not lost
    return ("reported" if whole else "partly"), " ".join([*said, *lost]), STRATEGY


def _selection(f: _Facts) -> _Filled:
    parts = []
    for stage, label in ((FILTER, "Title and abstract"), (FULLTEXT, "Full text")):
        people, blind, adjudicated, agent = f.screeners[stage]
        if people + agent + adjudicated:
            parts.append(
                f"{label}: {agent} decisions by the agent, {people} by people ({blind} made blind "
                f"to the agent's verdict), {adjudicated} adjudications."
            )
    if not parts:
        return _yours("no paper has been screened yet.")
    text = screeners_text(f.settings.reviewers, f.guide_adopted) + " " + " ".join(parts)
    if f.unsure_went_on:
        text += (
            f" {f.unsure_went_on} records with a final 'unsure' on title and abstract went on to "
            "full text."
        )
    return "reported", text, ["screening.csv", "prisma.json"]


def _collection(f: _Facts) -> _Filled:
    people, agent = f.answers_by
    if people + agent == 0:
        return _yours("no data have been extracted yet.")
    text = (
        f"Final answers: {people} from people, {agent} from the agent, which quotes the text "
        "and page each answer relies on, every quote checked against the paper."
    )
    return "reported", text, ["charting.csv"]


def _outcomes(f: _Facts) -> _Filled:
    if f.protocol is None or not f.protocol.outcomes:
        return _yours("the protocol names no outcomes.")
    text = "; ".join(f"{o.id}: {o.name}" for o in f.protocol.outcomes)
    return "reported", text, _protocol_file(f)


def _variables(f: _Facts) -> _Filled:
    if f.protocol is None or not f.protocol.extract_questions:
        return _yours("the protocol has no extract questions.")
    text = "; ".join(f"{q.id}: {q.text}" for q in f.protocol.extract_questions)
    return "reported", text, _protocol_file(f)


def _bias_method(f: _Facts) -> _Filled:
    tool = f.settings.appraisal_tool
    if tool is None:
        return _yours("no appraisal tool is set for this review.")
    used = f" (records use {f.tool[0]} {f.tool[1]})" if f.tool else ""
    text = f"Each included study is appraised with {tool}{used}, each judgement with its reason."
    return ("reported" if f.tool else "partly"), text, ["appraisals.jsonl"]


def _plan(what: str) -> Callable[[_Facts], _Filled]:
    def fill(f: _Facts) -> _Filled:
        if f.synthesis_plan is None:
            return _yours(f"no synthesis plan is recorded ({what}).")
        name = f"synthesis-plan.v{f.synthesis_plan:03d}.yaml"
        return "partly", f"The synthesis plan v{f.synthesis_plan} holds {what}.", [name]

    return fill


def _certainty(f: _Facts) -> _Filled:
    if f.certainty is None:
        return _yours("no certainty assessment is recorded.")
    name = f"certainty.v{f.certainty:03d}.yaml"
    return "partly", f"Certainty assessment v{f.certainty} rates each outcome.", [name]


def _reporting_bias(f: _Facts) -> _Filled:
    """Item 21: the certainty assessment rates reporting bias for each outcome (#444)."""
    if f.certainty is None:
        return _yours("no assessment of reporting bias is recorded.")
    name = f"certainty.v{f.certainty:03d}.yaml"
    text = f"Certainty assessment v{f.certainty} rates reporting bias for each outcome."
    return "partly", text, [name]


def _flow(f: _Facts) -> _Filled:
    cols = (f.flow.databases_and_registers, f.flow.other_methods)
    if not sum(c.records_identified for c in cols):
        return _yours("no records have been identified yet.")
    waiting = sum(c.awaiting_screening + c.awaiting_assessment for c in cols)
    text = (
        f"Records screened: {sum(c.records_screened for c in cols)}; reports assessed: "
        f"{sum(c.reports_assessed for c in cols)}; not retrieved: "
        f"{sum(c.reports_not_retrieved for c in cols)}; studies included: "
        f"{f.flow.studies_included} in {f.flow.reports_of_included_studies} reports."
    )
    if waiting:
        return "partly", text + f" {waiting} still to screen.", ["prisma.json", "prisma.md"]
    return "reported", text, ["prisma.json", "prisma.md"]


def _near_misses(f: _Facts) -> _Filled:
    reasons: dict[str, int] = {}
    for c in (f.flow.databases_and_registers, f.flow.other_methods):
        for r, n in c.reports_excluded_by_reason.items():
            reasons[r] = reasons.get(r, 0) + n
    if not reasons:
        return _yours("no report was excluded at full text.")
    text = "Reports excluded at full text, by reason: " + ", ".join(
        f"{r} {n}" for r, n in sorted(reasons.items())
    )
    text += ". Which of them seemed to meet the criteria is the authors' to say."
    return "partly", text, ["prisma.md", "screening.csv"]


def _characteristics(f: _Facts) -> _Filled:
    if not f.flow.studies_included:
        return _yours("no study is included yet.")
    text = f"The charted answers of {f.flow.studies_included} included studies."
    return "reported", text, ["charting.csv"]


def _bias_results(f: _Facts) -> _Filled:
    included = f.flow.included_study_ids
    if f.settings.appraisal_tool is None or not included:
        return _yours("no included study has been appraised.")
    done = [s for s in included if s in f.appraised]
    text = f"{len(done)} of {len(included)} included studies appraised."
    status: Status = "reported" if len(done) == len(included) else "partly"
    return (status if done else NOT_REPORTED), text, ["appraisals.jsonl"]


def _report(what: str) -> Callable[[_Facts], _Filled]:
    def fill(f: _Facts) -> _Filled:
        if f.report is None:
            return _yours(f"no report has been written yet ({what}).")
        return "partly", f"The report holds {what}; check it against the item.", [f.report]

    return fill


def _process_limits(f: _Facts) -> _Filled:
    notes = []
    agent = f.screeners[FILTER][3] + f.screeners[FULLTEXT][3]
    if agent:
        notes.append(f"{agent} screening decisions were drafted by an agent")
    missing = sum(
        c.reports_not_retrieved for c in (f.flow.databases_and_registers, f.flow.other_methods)
    )
    if missing:
        notes.append(f"{missing} reports could not be retrieved")
    if not notes:
        return _yours("the limitations are the authors' to write.")
    return "partly", "Starting points from the project: " + "; ".join(notes) + ".", ["prisma.json"]


def _registration(f: _Facts) -> _Filled:
    reg = f.meta.registration
    if reg is None and f.meta.not_registered:
        who = f" (recorded by {f.not_registered_by})" if f.not_registered_by else ""
        return "reported", f"The review was not registered{who}.", ["project.yaml"]
    if reg is None:
        return _yours(
            "whether the review is registered (record the registration, or that there is none)."
        )
    return "reported", f"{reg.registry}, {reg.id}, {reg.registered_on:%Y-%m-%d}.", ["project.yaml"]


def _protocol_access(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    text = f"Protocol v{f.meta.protocol_version} is in the project; say where readers can get it."
    return "partly", text, _protocol_file(f)


def _amendments(f: _Facts) -> _Filled:
    if f.protocol is None:
        return _yours("no protocol has been adopted yet.")
    if not f.amendments:
        return "reported", "The protocol was not amended.", _protocol_file(f)
    text = "; ".join(
        f"v{a.from_version} to v{a.version} by {a.by}: {a.reason}" for a in f.amendments
    )
    return "reported", text, _protocol_file(f)


def _field(name: str, what: str) -> Callable[[_Facts], _Filled]:
    def fill(f: _Facts) -> _Filled:
        value = getattr(f.meta, name)
        if value is None:
            return _yours(f"{what} are not recorded in the project.")
        return "reported", value, ["project.yaml"]

    return fill


def _availability(_: _Facts) -> _Filled:
    text = (
        "The screening record, charting table, flow counts and search strategy are exported; "
        "say where they, and any code, are shared."
    )
    return "partly", text, ["screening.csv", "charting.csv", "prisma.json", *STRATEGY]


_FILL: dict[str, Callable[[_Facts], _Filled]] = {
    "1": _title,
    "2": _abstract,
    "3": _authors("the rationale is the authors' to write."),
    "4": _objectives,
    "5": _eligibility,
    "6": _sources,
    "7": _search,
    "8": _selection,
    "9": _collection,
    "10a": _outcomes,
    "10b": _variables,
    "11": _bias_method,
    "12": _plan("the effect measures"),
    "13a": _plan("which studies go into each synthesis"),
    "13b": _plan("how the data are prepared"),
    "13c": _plan("how results are tabulated and displayed"),
    "13d": _plan("the synthesis methods"),
    "13e": _plan("how heterogeneity is explored"),
    "13f": _plan("any sensitivity analyses"),
    "14": _plan("how reporting bias is considered"),
    "15": _certainty,
    "16a": _flow,
    "16b": _near_misses,
    "17": _characteristics,
    "18": _bias_results,
    "19": _report("each study's results"),
    "20a": _report("the studies in each synthesis"),
    "20b": _report("the result of each synthesis"),
    "20c": _report("any heterogeneity found"),
    "20d": _report("any sensitivity analyses"),
    "21": _reporting_bias,
    "22": _certainty,
    "23a": _authors("the interpretation is the authors' to write."),
    "23b": _authors("the limitations of the evidence are the authors' to write."),
    "23c": _process_limits,
    "23d": _authors("the implications are the authors' to write."),
    "24a": _registration,
    "24b": _protocol_access,
    "24c": _amendments,
    "25": _field("funding", "the sources of support"),
    "26": _field("competing_interests", "the competing interests"),
    "27": _availability,
}


def checklist_2020_md(checklist: Checklist2020) -> str:
    """The checklist as a Markdown table for the person writing the paper."""
    lines = [
        f"# {checklist.name} checklist",
        "",
        'What this project recorded for each item. "Reported" means the project holds the facts, '
        'not that the paper says them yet; "not reported" items are left to write. Report the '
        f"abstract against {ABSTRACTS}, and the search in detail against PRISMA-S (the "
        "search-strategy appendix).",
        "",
        "| # | Section | Topic | Status | What the project recorded | Where |",
        "|---|---|---|---|---|---|",
    ]
    for i in checklist.items:
        cells = [i.item, i.section, i.topic, i.status, i.recorded, ", ".join(i.where)]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    return "\n".join(lines) + "\n"


def checklist_2020_csv(checklist: Checklist2020) -> str:
    """The checklist as CSV, one row per item or sub-item."""
    rows = [
        [i.item, i.section, i.topic, i.status, " ".join(i.recorded.split()), "; ".join(i.where)]
        for i in checklist.items
    ]
    return table(CHECKLIST_COLUMNS, rows)


def export_prisma_2020_checklist(store: Store) -> list[str]:
    """Write the PRISMA 2020 checklist (Markdown and CSV) under ``reports/``; returns the names."""
    checklist = prisma_2020_checklist(store)
    store.write_report_artifact(CHECKLIST_2020_MD, checklist_2020_md(checklist))
    store.write_report_artifact(CHECKLIST_2020_CSV, checklist_2020_csv(checklist))
    return [CHECKLIST_2020_MD, CHECKLIST_2020_CSV]
