"""Quality appraisal records: the agent's output, a person's confirmations and the approval check
(H8-5, contract C7).

The agent appraises each included *study* (C5) once with the project's tool
(:mod:`literate.core.appraisal_tools`): a design with its reason, the study's categories when the
tool has them, and one judgement per item, each with a reason. An answer whose option
``needs_quote`` carries a verbatim quote, the report it is from and the page; an answer that may
stand on the paper not reporting the point needs none. Every quote is checked
(:func:`~literate.core.quotes.check_quote`).

Records go to ``appraisals.jsonl``. An agent run on a study writes ids ``<run>:<item>``; the
study's current items are those of its newest agent run, and per item the newest record holds.
An item of the run that the agent did not judge validly (no quote for a "yes", an unknown answer,
not judged at all) is not dropped with the rest of the study: the run lists it, with the reason, in
an :data:`APPRAISAL_NEEDS_PERSON` event, and a person judges it as they would override one (H8-10).
Nothing the agent writes is final: a person confirms (``confirms`` names the agent's record) or
overrides it with a reason, and :func:`appraisal_gate` refuses approval until every current
judgement is a person's. A person may also correct a study's design (:func:`correct_design`).
PRISMA 2020 items 11 and 18 ask for the appraisal of each study.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

import jsonschema

from literate.core.appraisal_tools import AppraisalTool, load_tool
from literate.core.decisions import included_papers, require_person
from literate.core.fulltext import has_text
from literate.core.gates import approval_check
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Appraisal, Event, PageText, QuoteCheck, Study, utcnow
from literate.core.quotes import check_quote
from literate.core.stages import APPRAISAL
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.core.studies import studies

APPRAISAL_AGENT = "appraisal-agent"
"""The ``by`` on the appraisal agent's records."""
MAX_REASON = 2000
MAX_QUOTE = 1000
MAX_DESIGN = 200
APPRAISAL_NEEDS_PERSON = "appraisal.needs_person"
"""The event that lists the items of an agent run a person must judge, each with the reason: data
``study_id``, ``run``, ``tool``, ``tool_version``, ``items`` (``item_id``, ``category``,
``reason``) and, for a tool with categories, the study's ``categories``. A run of such a tool
writes it even with no item left, so its categories are known."""
APPRAISAL_DESIGN_CORRECTED = "appraisal.design_corrected"
"""A person's correction of a study's design: data ``study_id``, ``design``, ``reason``."""


class AppraisalError(ValueError):
    """Agent output or a person's judgement that cannot be recorded; nothing was written."""


def project_tool(store: Store) -> AppraisalTool:
    """The project's appraisal tool (its settings bundle names it).

    Raises:
        AppraisalError: the project's review type does not appraise.
        AppraisalToolError: the named tool is missing or invalid.
    """
    name = store.settings.appraisal_tool
    if name is None:
        raise AppraisalError(f"a {store.meta.review_type} review has no appraisal stage")
    return load_tool(name)


def included_studies(store: Store) -> list[Study]:
    """Studies with at least one report included at the last screening checkpoint (C3, C5)."""
    included = set(included_papers(store))
    return [s for s in studies(store).values() if included & set(s.report_ids)]


# ---- the agent's output


def output_schema(tool: AppraisalTool) -> dict[str, Any]:
    """What the agent submits for one study."""
    text = {"type": "string", "minLength": 1}
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "design": {**text, "maxLength": MAX_DESIGN},
            "design_reason": {**text, "maxLength": MAX_REASON},
            "judgements": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "item_id": text,
                        "answer": text,
                        "reason": {**text, "maxLength": MAX_REASON},
                        "quote": {"type": "string", "maxLength": MAX_QUOTE},
                        "paper_id": text,
                        "page": {"type": "integer", "minimum": 1, "maximum": 10_000},
                    },
                    "required": ["item_id", "answer", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["design", "design_reason", "judgements"],
        "additionalProperties": False,
    }
    if tool.categories:
        schema["properties"]["categories"] = {"type": "array", "items": text, "minItems": 1}
        schema["required"].append("categories")
    return schema


def output_rules(tool: AppraisalTool, report_ids: list[str]) -> dict[str, Any]:
    """The tool's own rules, checked by the runtime after the schema so a breach gets a
    correction turn: known item ids and answers, the study's report ids, every screening item
    answered, a quote, report and page for every answer whose option ``needs_quote``, and (unless
    the screening answers stop the appraisal) every criterion of each chosen category, or every
    criterion of a tool without categories (#395). :func:`study_output` still keeps an output
    that breaks the last rule after its correction turns, with a gap per missing item."""
    quoted = [a.id for a in tool.answers if a.needs_quote]
    item: dict[str, Any] = {
        "properties": {
            "item_id": {"enum": [c.id for c in tool.all_items()]},
            "answer": {"enum": [a.id for a in tool.answers]},
            "paper_id": {"enum": report_ids},
        },
        "if": {"properties": {"answer": {"enum": quoted}}, "required": ["answer"]},
        "then": {
            "required": ["quote", "paper_id", "page"],
            "properties": {"quote": {"pattern": r"\S"}},
        },
        "dependentRequired": {"quote": ["paper_id", "page"], "page": ["quote"]},
    }
    screening = [c.id for c in tool.screening.items] if tool.screening else []
    judgements: dict[str, Any] = {"items": item}
    if screening:
        judgements["allOf"] = [
            {"contains": {"properties": {"item_id": {"const": i}}, "required": ["item_id"]}}
            for i in screening
        ]
    rules: dict[str, Any] = {"type": "object", "properties": {"judgements": judgements}}
    if tool.categories:
        rules["properties"]["categories"] = {"items": {"enum": [c.id for c in tool.categories]}}
        wanted: list[dict[str, Any]] = [
            {
                "if": {
                    "properties": {"categories": {"contains": {"const": cat.id}}},
                    "required": ["categories"],
                },
                "then": _judges([c.id for c in cat.criteria], f"category {cat.id}"),
            }
            for cat in tool.categories
        ]
    else:
        wanted = [_judges([c.id for c in tool.criteria], "the tool")]
    stopped = _stopped(tool)
    rules["allOf"] = (
        wanted if stopped is None else [{"if": {"not": stopped}, "then": {"allOf": wanted}}]
    )
    return rules


def _judges(items: list[str], of: str) -> dict[str, Any]:
    """A rule on the whole output: ``judgements`` holds each of ``items``, the criteria of
    ``of``; a missing one is named in the correction."""
    return {
        "properties": {
            "judgements": {
                "allOf": [
                    {
                        "contains": {
                            "$comment": f"has no judgement for item {i}, a criterion of {of}: "
                            "judge every one of its criteria, each by its id exactly as written",
                            "properties": {"item_id": {"const": i}},
                            "required": ["item_id"],
                        }
                    }
                    for i in items
                ]
            }
        }
    }


def _stopped(tool: AppraisalTool) -> dict[str, Any] | None:
    """A schema an output matches when its screening answers stop the appraisal
    (:meth:`AppraisalTool.stops`): in some stop group, every item is judged with an answer other
    than the pass answer. ``None`` for a tool whose screening never stops it. An item not judged
    does not count here, as a gap does not in :func:`study_output`."""
    groups = tool.screening.stop_groups if tool.screening else ()
    if not groups:
        return None
    failed = [
        {
            "properties": {
                "judgements": {
                    "allOf": [
                        {
                            "contains": {
                                "properties": {
                                    "item_id": {"const": i},
                                    "answer": {"not": {"const": tool.pass_answer}},
                                },
                                "required": ["item_id", "answer"],
                            }
                        }
                        for i in group
                    ]
                }
            }
        }
        for group in groups
    ]
    return {"anyOf": failed}


@dataclass(frozen=True)
class Draft:
    """One checked judgement before its quote check."""

    item_id: str
    category: str | None
    answer: str
    reason: str
    quote: str | None
    paper_id: str | None
    page: int | None


@dataclass(frozen=True)
class Gap:
    """An item of a study the agent did not judge validly: a person judges it."""

    item_id: str
    category: str | None
    reason: str


@dataclass(frozen=True)
class StudyOutput:
    """A study's checked output: design, categories, one draft per item judged validly and one
    gap per expected item that was not; ``ignored`` lists given item ids that are not expected."""

    design: str
    design_reason: str
    categories: list[str]
    drafts: list[Draft]
    gaps: list[Gap] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)


_PREFIX = re.compile(r"^(?:item|criterion|question|q)\s*[-_.#:]?\s*", re.IGNORECASE)


def item_id_of(given: str, known: Collection[str]) -> str | None:
    """The tool's item id ``given`` names: itself, or itself without a prefix a model adds
    (``Q1``, ``item 1``) when that leaves a known id; ``None`` otherwise."""
    text = given.strip()
    if text in known:
        return text
    bare = _PREFIX.sub("", text)
    return bare if bare in known else None


def study_output(output: Any, tool: AppraisalTool, report_ids: list[str]) -> StudyOutput:
    """The agent's output for one study, checked against the tool, item by item.

    The expected items are the screening items, then (unless screening stops the appraisal) the
    criteria of the chosen categories, or every criterion of a tool without categories. A
    screening item that is a gap counts as passed, so it never stops the appraisal by itself.
    Each expected item judged validly is a draft; one missing, repeated or invalid (an unknown
    answer, a report not of this study, no quote for an answer that needs one) is a gap with
    its reason, and the other items are kept.

    Raises:
        AppraisalError: the design, its reason or the categories break the schema or the tool;
            then nothing of the output can be kept.
    """
    schema = output_schema(tool)
    top = {**schema, "properties": {**schema["properties"], "judgements": {"type": "array"}}}
    try:
        jsonschema.validate(output, top)
    except jsonschema.ValidationError as exc:
        raise AppraisalError(f"invalid appraisal output: {_short(exc.message)}") from exc
    categories = [str(c) for c in output.get("categories", [])]
    problem = tool.category_problem(categories)
    if problem:
        raise AppraisalError(f"categories: {problem}")
    item_schema = schema["properties"]["judgements"]["items"]
    known = {c.id for c in tool.all_items()}
    given: dict[str, list[Any]] = {}
    ignored: list[str] = []
    for raw in output["judgements"]:
        named = raw.get("item_id") if isinstance(raw, dict) else None
        item_id = item_id_of(named, known) if isinstance(named, str) else None
        if item_id is None:
            ignored.append(_short(str(named), 40))
        else:
            given.setdefault(item_id, []).append({**raw, "item_id": item_id})
    drafts: dict[str, Draft] = {}
    gaps: dict[str, Gap] = {}

    def judge(category: str | None, item_id: str) -> None:
        raws = given.get(item_id, [])
        if len(raws) != 1:
            gaps[item_id] = Gap(
                item_id, category, "judged more than once" if raws else "not judged"
            )
            return
        try:
            jsonschema.validate(raws[0], item_schema)
            drafts[item_id] = draft(tool, item_id, category, raws[0], report_ids)
        except jsonschema.ValidationError as exc:
            gaps[item_id] = Gap(item_id, category, _short(exc.message))
        except AppraisalError as exc:
            gaps[item_id] = Gap(item_id, category, str(exc).removeprefix(f"{item_id}: "))

    screening = [(None, c) for c in tool.screening.items] if tool.screening else []
    for category, item in screening:
        judge(category, item.id)
    answers = {i: d.answer for i, d in drafts.items()} | {i: tool.pass_answer for i in gaps}
    expected = screening + ([] if tool.stops(answers) else tool.criteria_for(categories))
    for category, item in expected[len(screening) :]:
        judge(category, item.id)
    order = [c.id for _, c in expected]
    ignored += [i for i in given if i not in order]
    return StudyOutput(
        " ".join(output["design"].split()),
        " ".join(output["design_reason"].split()),
        categories,
        [drafts[i] for i in order if i in drafts],
        [gaps[i] for i in order if i in gaps],
        ignored,
    )


def all_gaps(tool: AppraisalTool, reason: str) -> list[Gap]:
    """Every item of a tool without categories, each a gap with ``reason``: what a person judges
    for a study the agent could not appraise at all.

    Raises:
        AppraisalError: the tool has categories, so its items depend on the study's category.
    """
    if tool.categories:
        raise AppraisalError(f"{tool.id} has categories: the agent must choose the study's")
    screening = list(tool.screening.items) if tool.screening else []
    return [Gap(c.id, None, reason) for c in [*screening, *tool.criteria]]


def record_gaps(
    store: Store,
    tool: AppraisalTool,
    study_id: str,
    run: str,
    gaps: list[Gap],
    categories: list[str] | None = None,
    *,
    reports: list[str],
) -> None:
    """Record that agent run ``run`` on a study left ``gaps`` for a person, and the study's
    ``categories`` when the tool has them, so the criteria a person's screening answers
    un-stop are known (written before the run's judgements, so it marks the run's start)."""
    store.append(
        "events",
        Event(
            kind=APPRAISAL_NEEDS_PERSON,
            stage=APPRAISAL,
            by=APPRAISAL_AGENT,
            data={
                "study_id": study_id,
                "run": run,
                "tool": tool.id,
                "tool_version": tool.version,
                "reports": reports,
                "items": [
                    {"item_id": g.item_id, "category": g.category, "reason": g.reason} for g in gaps
                ],
                **({"categories": categories} if categories else {}),
            },
        ),
    )


def draft(
    tool: AppraisalTool,
    item_id: str,
    category: str | None,
    raw: dict[str, Any],
    report_ids: list[str],
) -> Draft:
    """One judgement checked against the tool's answers and the study's reports.

    Raises:
        AppraisalError: an unknown answer, a blank reason, a quote without its report and page
            (or the reverse), a report not of the study, or no quote for an answer that needs one.
    """
    answers = {a.id: a for a in tool.answers}
    answer = str(raw.get("answer", "")).strip()
    if answer not in answers:
        raise AppraisalError(f"{item_id}: {answer[:40]!r} is not one of {list(answers)}")
    reason = " ".join(str(raw.get("reason", "")).split())
    if not reason:
        raise AppraisalError(f"{item_id}: a judgement needs a reason")
    quote = " ".join(str(raw.get("quote") or "").split()) or None
    paper, page = raw.get("paper_id"), raw.get("page")
    if quote is None and answers[answer].needs_quote:
        raise AppraisalError(f"{item_id}: the answer {answer!r} needs a quote from the paper")
    if (quote is None) != (page is None) or (quote is not None and paper is None):
        raise AppraisalError(f"{item_id}: a quote needs its report and page, and only a quote")
    if paper is not None and paper not in report_ids:
        raise AppraisalError(f"{item_id}: {paper} is not a report of this study")
    if quote is not None and len(quote) > MAX_QUOTE:
        raise AppraisalError(f"{item_id}: the quote is longer than {MAX_QUOTE} characters")
    return Draft(item_id, category, answer, reason, quote, paper if quote else None, page)


def check(store: Store, item: Draft) -> QuoteCheck | None:
    """The quote check of a draft's quote against its report's pages; ``None`` without a quote."""
    if item.quote is None or item.paper_id is None or item.page is None:
        return None
    return check_quote(item.quote, pages(store, item.paper_id), item.page).check


def pages(store: Store, paper_id: str) -> list[PageText]:
    """A report's page text, empty when it has none."""
    try:
        return store.read_pages(paper_id)
    except UnknownRecordError:
        return []


NO_TEXT_REMEDY = (
    "Upload a report's full text, or go back to full-text screening and mark its reports not "
    "retrieved."
)
"""What a person does about an included study with no page text; the gate and the run say it.
Both steps work from ``appraisal``: an upload gives the agent text to read, and a report marked
not retrieved is no longer an included paper. Excluding it at full text is not offered: a report
with no text and no retrieval record is still waiting for its PDF, and a decision on it is
refused. Kept short: the run's failure is cut to the tools' error length."""


def has_page_text(store: Store, study: Study) -> bool:
    """Whether any report of ``study`` has page text for the appraisal agent to read
    (:func:`~literate.core.fulltext.has_text`)."""
    return any(has_text(store, r) for r in study.report_ids)


def new_run() -> str:
    """A fresh run id for one agent appraisal of a study."""
    return uuid.uuid4().hex[:12]


# ---- the current state


def run_of(record: Appraisal) -> str:
    """The agent run an agent record belongs to (its id is ``<run>:<item>``)."""
    return record.id.split(":", 1)[0]


@dataclass(frozen=True)
class Run:
    """A study's newest agent run: its id, when it started, the items it left for a person and,
    when its event recorded them, the study's categories. ``stuck`` says why the study cannot be
    finished without a new agent run (its categories are unknown), else ``None``."""

    id: str
    start: datetime
    gaps: dict[str, Gap]
    categories: tuple[str, ...] | None = None
    stuck: str | None = None


UNSTOPPED = "the screening answers no longer stop the appraisal"
"""The reason on an item a person must judge because a person's screening answers un-stopped
the appraisal the agent's run had stopped."""


def _reports_now(store: Store) -> dict[str, frozenset[str]]:
    """Each study's report ids as linked now, by study id."""
    return {sid: frozenset(s.report_ids) for sid, s in studies(store).items()}


def made_for(record: Appraisal, now: dict[str, frozenset[str]]) -> bool:
    """Whether ``record`` was made for its study as linked now (#772). A relink that changes a
    study's reports, or gives its id to another study, leaves its judgements behind: they are not
    the study's any more. A record from before #772 has no ``reports``: it counts while the report
    it was read from is still one of the study's."""
    reports = now.get(record.study_id)
    if reports is None:
        return False
    if record.reports is not None:
        return frozenset(record.reports) == reports
    return record.paper_id in reports


def standing(store: Store) -> list[Appraisal]:
    """The appraisal records that still stand after relinks (#772), in log order: a person's
    record made for its study as linked now (:func:`made_for`), and an agent's record of a run none
    of whose records is stale. For readers of the whole log (the exports, the cost estimate).
    A limit for records from before #772 (no ``reports``): a person's record read from a report
    still in the study stands even when its agent run was dropped, until the next run replaces it,
    so the exports may count that study as appraised meanwhile while the gate does not."""
    records = store.read("appraisals")
    now = _reports_now(store)
    stale_runs = {
        (r.study_id, run_of(r)) for r in records if r.by == APPRAISAL_AGENT and not made_for(r, now)
    }
    return [
        r
        for r in records
        if made_for(r, now)
        and not (r.by == APPRAISAL_AGENT and (r.study_id, run_of(r)) in stale_runs)
    ]


def runs(store: Store, tool: AppraisalTool) -> dict[str, Run]:
    """Each study's newest agent run under ``tool``, from its judgements and its
    :data:`APPRAISAL_NEEDS_PERSON` event (a run may have only the latter). A run made for the study
    as it was linked before a relink (:func:`made_for`) is left out, so the study is appraised
    again (#772)."""
    starts: dict[tuple[str, str], datetime] = {}
    gaps: dict[tuple[str, str], dict[str, Gap]] = {}
    chosen: dict[tuple[str, str], tuple[str, ...]] = {}
    now = _reports_now(store)
    stale: set[tuple[str, str]] = set()  # runs made for a study as it was linked before (#772)
    for r in store.read("appraisals"):
        if r.by == APPRAISAL_AGENT and r.tool == tool.id and r.tool_version == tool.version:
            key = (r.study_id, run_of(r))
            if not made_for(r, now):
                stale.add(key)
                continue
            starts[key] = min(starts.get(key, r.time), r.time)
    for e in store.read("events"):
        data = e.data
        if (
            e.kind != APPRAISAL_NEEDS_PERSON
            or data.get("tool") != tool.id
            or data.get("tool_version") != tool.version
        ):
            continue
        key = (str(data.get("study_id")), str(data.get("run")))
        recorded = data.get("reports")
        if (
            key in stale
            or key[0] not in now
            or (isinstance(recorded, list) and frozenset(map(str, recorded)) != now[key[0]])
        ):
            continue  # made for the study as it was linked before (#772)
        starts[key] = min(starts.get(key, e.time), e.time)
        gaps[key] = {
            str(g["item_id"]): Gap(str(g["item_id"]), g.get("category"), str(g.get("reason", "")))
            for g in data.get("items", [])
            if isinstance(g, dict) and "item_id" in g
        }
        if isinstance(data.get("categories"), list):
            chosen[key] = tuple(str(c) for c in data["categories"])
    for key in stale:  # one record made for the study as linked before makes the whole run stale
        starts.pop(key, None)
        gaps.pop(key, None)
    latest: dict[str, Run] = {}
    for (study, run), start in starts.items():
        if study not in latest or start >= latest[study].start:
            key = (study, run)
            latest[study] = Run(run, start, gaps.get(key, {}), chosen.get(key))
    return latest


def current(store: Store, tool: AppraisalTool) -> dict[str, dict[str, Appraisal]]:
    """Each appraised study's current judgements under ``tool``: the items of its newest agent
    run, each with the newest record for it (the agent's, or a person's made after it), and a
    person's judgement of an item the run left for a person. A study whose run left every item
    to a person, none judged yet, has an empty dict."""
    return _state(store, tool)[1]


def needs_person(store: Store, tool: AppraisalTool) -> dict[str, list[Gap]]:
    """Per study, the items its newest agent run left for a person that no person has judged."""
    latest, now = _state(store, tool)
    return {
        study: [g for g in run.gaps.values() if g.item_id not in now[study]]
        for study, run in latest.items()
    }


def earlier(store: Store, tool: AppraisalTool) -> dict[str, dict[str, Appraisal]]:
    """Per study and item, the newest judgement a person made under ``tool`` **before** the
    study's newest agent run started (#395). After a send-back the new run's drafts replace every
    item, so such a judgement is no longer current (:func:`current`); it stays in the log, and
    this is how a page shows it beside the new draft. A study never appraised again has none. A
    person's judgement made for a study as it was linked before a relink goes to the study its
    report is in now (#772), so it is not lost with the stale drafts; where two such judgements of
    one item meet (a relink merged two studies), one made under the study's id wins, else the
    newer. All stay in the log."""
    latest = runs(store, tool)
    now = _reports_now(store)
    holder = {report: sid for sid, reports in now.items() for report in reports}
    found: dict[str, dict[str, Appraisal]] = {}
    own: set[tuple[str, str]] = set()  # items with a judgement made under the study's own id
    for r in store.read("appraisals"):
        if r.by == APPRAISAL_AGENT or r.tool != tool.id or r.tool_version != tool.version:
            continue
        # a judgement a relink left behind is offered to the study its report is in now (#772);
        # one made for the study itself wins over it, and the newest of each kind is kept
        study = r.study_id if made_for(r, now) else holder.get(r.paper_id)
        run = latest.get(study) if study is not None else None
        if study is None or run is None or r.time >= run.start:
            continue
        mine = r.study_id == study  # made under this study's id (relinked or not)
        if not mine and (study, r.item_id) in own:
            continue
        if mine:
            own.add((study, r.item_id))
        found.setdefault(study, {})[r.item_id] = r  # the log is in time order
    return found


def _state(
    store: Store, tool: AppraisalTool
) -> tuple[dict[str, Run], dict[str, dict[str, Appraisal]]]:
    """The newest runs, with the items a person's screening answers un-stopped added to their
    gaps (:func:`unstopped`), and each study's current judgements."""
    latest = runs(store, tool)
    now = _reports_now(store)
    result: dict[str, dict[str, Appraisal]] = {study: {} for study in latest}
    later: list[Appraisal] = []
    for r in store.read("appraisals"):
        run = latest.get(r.study_id)
        if run is None or r.tool != tool.id or r.tool_version != tool.version:
            continue
        if not made_for(r, now):
            continue  # made for the study as it was linked before a relink (#772)
        items = result[r.study_id]
        if r.by == APPRAISAL_AGENT:
            if run_of(r) == run.id:
                items[r.item_id] = r
        elif r.time >= run.start:  # a person's record after the current run started
            if r.item_id in items or r.item_id in run.gaps:
                items[r.item_id] = r
            else:
                later.append(r)
    for study, run in list(latest.items()):
        latest[study] = unstopped(tool, run, result[study])
    for r in later:  # a person's judgement of an item un-stopped by their screening answers
        if r.item_id in latest[r.study_id].gaps:
            result[r.study_id][r.item_id] = r
    return latest, result


def unstopped(tool: AppraisalTool, run: Run, items: dict[str, Appraisal]) -> Run:
    """``run`` with a gap (reason :data:`UNSTOPPED`) for each criterion it did not judge or
    leave for a person although the study's current screening answers (``items``, a screening
    gap not yet judged counting as passed, as in :func:`study_output`) do not stop the
    appraisal: the agent stopped at screening and a person's answer un-stopped it. The criteria
    are those of the run's categories, from its event or else its judgements; when a tool with
    categories has neither, the run is ``stuck``."""
    if tool.screening is None:
        return run
    answers = {i: tool.pass_answer for i in run.gaps} | {i: r.judgement for i, r in items.items()}
    screening = {c.id for c in tool.screening.items}
    if tool.stops({i: a for i, a in answers.items() if i in screening}):
        return run
    categories = run.categories
    if categories is None:
        seen = [r.category for r in items.values() if r.category is not None]
        seen += [g.category for g in run.gaps.values() if g.category is not None]
        categories = tuple(dict.fromkeys(seen))
    if tool.categories and not categories:
        return replace(
            run,
            stuck="its screening answers no longer stop the appraisal, but the agent recorded "
            "no categories for it: send appraisal back so the agent appraises it again",
        )
    added = {
        c.id: Gap(c.id, category, UNSTOPPED)
        for category, c in tool.criteria_for(list(categories))
        if c.id not in answers
    }
    return replace(run, gaps={**run.gaps, **added}) if added else run


def is_final(record: Appraisal) -> bool:
    """Whether a person has confirmed or made this judgement."""
    return record.by != APPRAISAL_AGENT


# ---- a person's judgements


def _at_appraisal(store: Store) -> None:
    """Refuse a person's judgement unless the project is at ``appraisal``."""
    at = StageMachine(store).current_checkpoint
    if at != APPRAISAL:
        raise TransitionError(f"judgements are recorded at {APPRAISAL!r}; the project is at {at!r}")


def _current_item(store: Store, study_id: str, item_id: str) -> Appraisal:
    tool = project_tool(store)
    latest, now = _state(store, tool)
    record = now.get(study_id, {}).get(item_id)
    if record is None:
        if item_id in (latest[study_id].gaps if study_id in latest else {}):
            raise AppraisalError(
                f"the agent did not judge {study_id} {item_id}: give your own judgement"
            )
        raise AppraisalError(f"{study_id} has no current appraisal of {item_id}")
    return record


def confirm(store: Store, study_id: str, item_id: str, by: str) -> Appraisal:
    """Append a person's confirmation of the agent's current judgement, as it is.

    Raises:
        DecisionError: ``by`` is not a person.
        AppraisalError: no current agent judgement for the item. Nothing is written.
    """
    require_person(by)
    _at_appraisal(store)
    record = _current_item(store, study_id, item_id)
    if record.by != APPRAISAL_AGENT:
        raise AppraisalError(f"{study_id} {item_id} is already a person's judgement")
    confirmed = record.model_copy(
        update={
            "id": uuid.uuid4().hex,
            "by": by,
            "confirms": record.id,
            "time": utcnow(),
            "protocol_version": store.meta.protocol_version,
        }
    )
    store.append("appraisals", confirmed)
    return confirmed


def confirm_study(store: Store, study_id: str, by: str) -> tuple[list[Appraisal], list[str]]:
    """Confirm every unconfirmed agent judgement of a study at once, except one whose quote was
    ``not_found``: a person opens each of those. Returns the records and the items skipped."""
    require_person(by)
    _at_appraisal(store)
    tool = project_tool(store)
    items = current(store, tool).get(study_id)
    if items is None:
        raise AppraisalError(f"{study_id} has no appraisal")
    done, skipped = [], []
    for item_id, record in items.items():
        if record.by != APPRAISAL_AGENT:
            continue
        if record.quote_check == "not_found":
            skipped.append(item_id)
            continue
        done.append(confirm(store, study_id, item_id, by))
    return done, skipped


def override(
    store: Store,
    study_id: str,
    item_id: str,
    *,
    judgement: str,
    reason: str,
    by: str,
    quote: str | None = None,
    paper_id: str | None = None,
    page: int | None = None,
) -> Appraisal:
    """Append a person's own judgement of a current item, or of an item the agent's run left
    for a person, with a reason and, when the answer needs one, a quote (which is checked).

    Raises:
        DecisionError: ``by`` is not a person.
        AppraisalError: not an item of the study's current run, an invalid answer, no reason, or
            a missing quote.
    """
    require_person(by)
    _at_appraisal(store)
    tool = project_tool(store)
    latest, now = _state(store, tool)
    study = studies(store).get(study_id)
    found = now.get(study_id, {}).get(item_id)
    gap = latest[study_id].gaps.get(item_id) if study_id in latest else None
    if found is None and (gap is None or study is None):
        raise AppraisalError(f"{study_id} has no current appraisal of {item_id}")
    category = found.category if found is not None else gap.category if gap else None
    fallback = found.paper_id if found is not None else study.primary_report if study else ""
    reports = study.report_ids if study is not None else [fallback]
    raw = {
        "answer": judgement,
        "reason": reason,
        "quote": quote,
        "paper_id": paper_id,
        "page": page,
    }
    item = draft(tool, item_id, category, raw, reports)
    made = Appraisal(
        id=uuid.uuid4().hex,
        study_id=study_id,
        paper_id=item.paper_id or fallback,
        tool=tool.id,
        tool_version=tool.version,
        category=category,
        item_id=item_id,
        judgement=item.answer,
        reason=item.reason,
        quote=item.quote,
        page=item.page,
        quote_check=check(store, item),
        by=by,
        protocol_version=store.meta.protocol_version,
        reports=list(study.report_ids) if study is not None else None,
    )
    store.append("appraisals", made)
    return made


def correct_design(store: Store, study_id: str, *, design: str, reason: str, by: str) -> Study:
    """Append a person's correction of an included study's design, with the reason; the newest
    study record holds, so the appraisal export reads it, and an
    :data:`APPRAISAL_DESIGN_CORRECTED` event marks it as a person's for the methods export.

    Raises:
        DecisionError: ``by`` is not a person.
        AppraisalError: not an included study, or a blank or too long design or reason.
    """
    require_person(by)
    _at_appraisal(store)
    study = next((s for s in included_studies(store) if s.study_id == study_id), None)
    if study is None:
        raise AppraisalError(f"{study_id} is not an included study")
    design, reason = " ".join(design.split()), " ".join(reason.split())
    if not design or len(design) > MAX_DESIGN:
        raise AppraisalError(f"a design is 1 to {MAX_DESIGN} characters")
    if not reason or len(reason) > MAX_REASON:
        raise AppraisalError(f"a design correction needs a reason of 1 to {MAX_REASON} characters")
    corrected = study.model_copy(
        update={"design": design, "design_reason": reason, "by": by, "time": utcnow()}
    )
    store.append("studies", corrected)
    store.append(
        "events",
        Event(
            kind=APPRAISAL_DESIGN_CORRECTED,
            stage=APPRAISAL,
            by=by,
            data={"study_id": study_id, "design": design, "reason": reason},
        ),
    )
    return corrected


# ---- the approval check


@dataclass(frozen=True)
class AppraisalOpen:
    """What keeps ``appraisal`` from being approved, as its gate works it out (#966): the progress
    route (#965) reads the same lists, so the strip and Approve cannot disagree."""

    included: tuple[str, ...]
    """The included studies, in order."""
    appraised: tuple[str, ...]
    """Included studies with an agent run (judged, whatever is left to confirm)."""
    textless: tuple[str, ...]
    """Unappraised studies with no report that has page text."""
    waiting: tuple[str, ...]
    """Unappraised studies the agent can still appraise."""
    stuck: tuple[tuple[str, str], ...]
    """``(study, why)`` for a study whose run cannot be finished."""
    open_items: tuple[tuple[str, str], ...]
    """``(study, item)`` judgements still only the agent's, and items left for a person that no
    person has judged (the item reads ``"<id> (not judged by the agent)"``)."""

    def studies_to_confirm(self) -> list[str]:
        """Appraised studies with something a person still has to do, in order."""
        left = {s for s, _ in self.stuck} | {s for s, _ in self.open_items}
        return [s for s in self.appraised if s in left]


def appraisal_open(store: Store) -> AppraisalOpen:
    """The lists ``appraisal``'s approval gate refuses on.

    Raises:
        AppraisalError: the review type has no appraisal tool (the gate never asks then).
        AppraisalToolError: the review type's tool file is missing or invalid.
    """
    tool = project_tool(store)
    latest, now = _state(store, tool)
    studies = included_studies(store)
    included = [s.study_id for s in studies]
    unappraised = [s for s in studies if s.study_id not in latest]
    # a study the agent has nothing to read cannot be appraised by another run (#395)
    textless = [s.study_id for s in unappraised if not has_page_text(store, s)]
    waiting = [s.study_id for s in unappraised if s.study_id not in textless]
    appraised = [s for s in included if s in latest]
    return AppraisalOpen(
        included=tuple(included),
        appraised=tuple(appraised),
        textless=tuple(textless),
        waiting=tuple(waiting),
        stuck=tuple((s, why) for s in appraised if (why := latest[s].stuck)),
        open_items=tuple(
            [
                (s, item)
                for s in appraised
                for item, record in now[s].items()
                if not is_final(record)
            ]
            + [
                (s, f"{gap} (not judged by the agent)")
                for s in appraised
                for gap in latest[s].gaps
                if gap not in now[s]
            ]
        ),
    )


@approval_check(APPRAISAL)
def appraisal_gate(store: Store, by: str) -> str | None:
    """Refuse approval while an included study is unappraised, any current judgement is still
    only the agent's, or an item the agent left for a person is unjudged: a person confirms or
    overrides each one (a not-found quote included) and judges each left one.
    A review type without appraisal never reaches the checkpoint; the machine refuses it."""
    if store.settings.appraisal_tool is None:
        return None
    blocked = appraisal_open(store)  # the progress route reads the same lists
    textless, waiting = list(blocked.textless), list(blocked.waiting)
    if textless:
        also = f" {len(waiting)} more are not appraised yet ({_first(waiting)})." if waiting else ""
        return (
            f"{len(textless)} included studies cannot be appraised: no report of theirs has "
            f"page text ({_first(textless)}). {NO_TEXT_REMEDY}{also}"
        )
    if waiting:
        return f"{len(waiting)} included studies are not appraised ({_first(waiting)})"
    # every included study is appraised from here on, so these are the included studies' lists
    stuck = [f"{study}: {why}" for study, why in blocked.stuck]
    if stuck:
        return f"{len(stuck)} studies cannot be finished ({_first(stuck, 2)})"
    open_items = [f"{study} {item}" for study, item in blocked.open_items]
    if open_items:
        return (
            f"{len(open_items)} judgements are not confirmed or overridden by a person "
            f"({_first(open_items)})"
        )
    return None


def _first(ids: list[str], limit: int = 5) -> str:
    return ", ".join(ids[:limit]) + (", …" if len(ids) > limit else "")


def _short(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
