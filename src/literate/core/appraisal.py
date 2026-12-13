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
Nothing the agent writes is final: a person confirms (``confirms`` names the agent's record) or
overrides it with a reason, and :func:`appraisal_gate` refuses approval until every current
judgement is a person's. PRISMA 2020 items 11 and 18 ask for the appraisal of each study.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import jsonschema

from literate.core.appraisal_tools import AppraisalTool, load_tool
from literate.core.decisions import included_papers, require_person
from literate.core.gates import approval_check
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Appraisal, PageText, QuoteCheck, Study, utcnow
from literate.core.quotes import check_quote
from literate.core.stages import APPRAISAL
from literate.core.store import ProjectStore, UnknownRecordError
from literate.core.studies import studies

APPRAISAL_AGENT = "appraisal-agent"
"""The ``by`` on the appraisal agent's records."""
MAX_REASON = 2000
MAX_QUOTE = 1000
MAX_DESIGN = 200


class AppraisalError(ValueError):
    """Agent output or a person's judgement that cannot be recorded; nothing was written."""


def project_tool(store: ProjectStore) -> AppraisalTool:
    """The project's appraisal tool (its settings bundle names it).

    Raises:
        AppraisalError: the project's review type does not appraise.
        AppraisalToolError: the named tool is missing or invalid.
    """
    name = store.settings.appraisal_tool
    if name is None:
        raise AppraisalError(f"a {store.meta.review_type} review has no appraisal stage")
    return load_tool(name)


def included_studies(store: ProjectStore) -> list[Study]:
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
    answered, and a quote, report and page for every answer whose option ``needs_quote``."""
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
    return rules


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
class StudyOutput:
    """A study's checked output: design, categories and one draft per expected item."""

    design: str
    design_reason: str
    categories: list[str]
    drafts: list[Draft]


def study_output(output: Any, tool: AppraisalTool, report_ids: list[str]) -> StudyOutput:
    """The agent's output for one study, checked against the tool.

    The expected items are the screening items, then (unless screening stops the appraisal) the
    criteria of the chosen categories, or every criterion of a tool without categories.

    Raises:
        AppraisalError: the output breaks the schema or the tool: categories, a missing, unknown
            or repeated item, an unknown answer, a report not of this study, or a needed quote.
    """
    try:
        jsonschema.validate(output, output_schema(tool))
    except jsonschema.ValidationError as exc:
        raise AppraisalError(f"invalid appraisal output: {_short(exc.message)}") from exc
    categories = [str(c) for c in output.get("categories", [])]
    problem = tool.category_problem(categories)
    if problem:
        raise AppraisalError(f"categories: {problem}")
    raw = {j["item_id"]: j for j in output["judgements"]}
    given = [j["item_id"] for j in output["judgements"]]
    screening = [(None, c) for c in tool.screening.items] if tool.screening else []
    answers = {i: raw[i]["answer"] for i, _ in ((c.id, c) for _, c in screening) if i in raw}
    expected = screening + ([] if tool.stops(answers) else tool.criteria_for(categories))
    ids = [c.id for _, c in expected]
    problems = []
    if len(set(given)) != len(given):
        problems.append(
            f"judged more than once: {sorted({i for i in given if given.count(i) > 1})}"
        )
    if unexpected := [i for i in given if i not in ids]:
        problems.append(f"not expected for this study: {unexpected}")
    if missing := [i for i in ids if i not in raw]:
        problems.append(f"not judged: {missing}")
    if problems:
        raise AppraisalError("; ".join(problems))
    drafts = [
        draft(tool, item.id, category, raw[item.id], report_ids) for category, item in expected
    ]
    return StudyOutput(
        " ".join(output["design"].split()),
        " ".join(output["design_reason"].split()),
        categories,
        drafts,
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


def check(store: ProjectStore, item: Draft) -> QuoteCheck | None:
    """The quote check of a draft's quote against its report's pages; ``None`` without a quote."""
    if item.quote is None or item.paper_id is None or item.page is None:
        return None
    return check_quote(item.quote, pages(store, item.paper_id), item.page).check


def pages(store: ProjectStore, paper_id: str) -> list[PageText]:
    """A report's page text, empty when it has none."""
    try:
        return store.read_pages(paper_id)
    except UnknownRecordError:
        return []


def new_run() -> str:
    """A fresh run id for one agent appraisal of a study."""
    return uuid.uuid4().hex[:12]


# ---- the current state


def run_of(record: Appraisal) -> str:
    """The agent run an agent record belongs to (its id is ``<run>:<item>``)."""
    return record.id.split(":", 1)[0]


def current(store: ProjectStore, tool: AppraisalTool) -> dict[str, dict[str, Appraisal]]:
    """Each study's current judgements under ``tool``: the items of its newest agent run, each
    with the newest record for it (the agent's, or a person's made after it)."""
    records = [
        r for r in store.read("appraisals") if r.tool == tool.id and r.tool_version == tool.version
    ]
    latest_run: dict[str, str] = {}
    for r in records:
        if r.by == APPRAISAL_AGENT:
            latest_run[r.study_id] = run_of(r)
    result: dict[str, dict[str, Appraisal]] = {}
    for r in records:
        run = latest_run.get(r.study_id)
        if run is None:
            continue
        items = result.setdefault(r.study_id, {})
        if r.by == APPRAISAL_AGENT:
            if run_of(r) == run:
                items[r.item_id] = r
        elif r.item_id in items:  # a person's record after the current agent run's
            items[r.item_id] = r
    return result


def is_final(record: Appraisal) -> bool:
    """Whether a person has confirmed or made this judgement."""
    return record.by != APPRAISAL_AGENT


# ---- a person's judgements


def _at_appraisal(store: ProjectStore) -> None:
    """Refuse a person's judgement unless the project is at ``appraisal``."""
    at = StageMachine(store).current_checkpoint
    if at != APPRAISAL:
        raise TransitionError(f"judgements are recorded at {APPRAISAL!r}; the project is at {at!r}")


def _current_item(store: ProjectStore, study_id: str, item_id: str) -> Appraisal:
    tool = project_tool(store)
    record = current(store, tool).get(study_id, {}).get(item_id)
    if record is None:
        raise AppraisalError(f"{study_id} has no current appraisal of {item_id}")
    return record


def confirm(store: ProjectStore, study_id: str, item_id: str, by: str) -> Appraisal:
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


def confirm_study(store: ProjectStore, study_id: str, by: str) -> tuple[list[Appraisal], list[str]]:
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
    store: ProjectStore,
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
    """Append a person's own judgement of a current item, with a reason and, when the answer
    needs one, a quote (which is checked).

    Raises:
        DecisionError: ``by`` is not a person.
        AppraisalError: no current item, an invalid answer, no reason, or a missing quote.
    """
    require_person(by)
    _at_appraisal(store)
    tool = project_tool(store)
    record = _current_item(store, study_id, item_id)
    study = studies(store).get(study_id)
    reports = study.report_ids if study is not None else [record.paper_id]
    raw = {
        "answer": judgement,
        "reason": reason,
        "quote": quote,
        "paper_id": paper_id,
        "page": page,
    }
    item = draft(tool, item_id, record.category, raw, reports)
    made = Appraisal(
        id=uuid.uuid4().hex,
        study_id=study_id,
        paper_id=item.paper_id or record.paper_id,
        tool=tool.id,
        tool_version=tool.version,
        category=record.category,
        item_id=item_id,
        judgement=item.answer,
        reason=item.reason,
        quote=item.quote,
        page=item.page,
        quote_check=check(store, item),
        by=by,
        protocol_version=store.meta.protocol_version,
    )
    store.append("appraisals", made)
    return made


# ---- the approval check


@approval_check(APPRAISAL)
def appraisal_gate(store: ProjectStore, by: str) -> str | None:
    """Refuse approval while an included study is unappraised or any current judgement is still
    only the agent's: a person confirms or overrides each one (a not-found quote included).
    A review type without appraisal never reaches the checkpoint; the machine refuses it."""
    if store.settings.appraisal_tool is None:
        return None
    tool = project_tool(store)
    now = current(store, tool)
    included = [s.study_id for s in included_studies(store)]
    unappraised = [s for s in included if s not in now]
    if unappraised:
        return f"{len(unappraised)} included studies are not appraised ({_first(unappraised)})"
    open_items = [
        f"{study} {item}"
        for study in included
        for item, record in now[study].items()
        if not is_final(record)
    ]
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
