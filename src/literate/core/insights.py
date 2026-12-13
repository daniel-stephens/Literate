"""What happened to the papers, as buckets the web UI can draw (backlog H5-8).

Every number comes from the log and the decision record (SPEC §2 rule 3); nothing is typed or asked
of a model. Each :class:`Bucket` names the papers behind its count, so a person can open what a bar
or a box in the diagram is made of (rule 2). The identification counts are the exception: they count
records, such as duplicates, that have no paper to open.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from literate.core.answers import NOT_REPORTED, FinalAnswer, final_answers
from literate.core.decisions import MANUAL, FinalDecision
from literate.core.dual import shown_agent_decisions, shown_final_decisions
from literate.core.models import Decision, PaperRecord
from literate.core.prisma import Identification, identification
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.store import ProjectStore

UNKNOWN_YEAR = "unknown"
QUOTE_CHECKS = {
    "exact": "Exact match on the cited page",
    "fuzzy": "Close match on or next to the cited page",
    "wrong_page": "Found on another page",
    "not_found": "Not found in the paper",
    "unchecked": "Not checked",
}


class Bucket(BaseModel):
    """One number and the papers behind it.

    ``count`` is the number shown. It equals the number of ``paper_ids`` except for quote checks,
    which count answers (a paper has several).
    """

    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    count: int
    paper_ids: tuple[str, ...] = ()


def _bucket(key: str, label: str, papers: Iterable[str]) -> Bucket:
    ids = tuple(papers)
    return Bucket(key=key, label=label, count=len(ids), paper_ids=ids)


class PaperFlow(BaseModel):
    """The funnel: the library, the agent's first pass, a person's check, what is left.

    It always adds up: ``after_agent = library - agent_removed`` and
    ``after_person = after_agent - person_removed + person_restored =
    included + unsure + undecided``.
    """

    model_config = ConfigDict(frozen=True)

    library: Bucket
    agent_screened: Bucket
    """Papers with a current agent decision, whatever it was."""
    agent_removed: Bucket
    """Papers the agent excluded."""
    after_agent: Bucket
    person_removed: Bucket
    """Papers left after the agent that a person excluded (with or without an agent decision)."""
    person_restored: Bucket
    """Papers the agent excluded that a person kept."""
    after_person: Bucket
    included: Bucket
    unsure: Bucket
    undecided: Bucket
    """Papers with no decision yet, from anyone."""


class YearCount(BaseModel):
    """One publication year: the papers in the library, and those of them included."""

    model_config = ConfigDict(frozen=True)

    year: str
    library: Bucket
    included: Bucket


class QuestionChart(BaseModel):
    """How the included papers answered one category or yes/no question."""

    model_config = ConfigDict(frozen=True)

    question_id: str
    text: str
    answer_type: str
    buckets: tuple[Bucket, ...]


class Insights(BaseModel):
    """The flow and the chart data of one project."""

    model_config = ConfigDict(frozen=True)

    protocol_version: int
    identification: Identification
    flow: PaperFlow
    exclusion_reasons: tuple[Bucket, ...]
    """Excluded papers per deciding criterion, most first; a paper naming several counts in each."""
    deciders: tuple[Bucket, ...]
    years: tuple[YearCount, ...]
    sources: tuple[Bucket, ...]
    answers: tuple[QuestionChart, ...]
    quote_checks: tuple[Bucket, ...]


def _adopted(store: ProjectStore) -> Protocol | None:
    version = store.meta.protocol_version
    return protocol_from_yaml(store.read_version("protocol", version)) if version >= 1 else None


def _flow(
    library: list[str], agent: dict[str, Decision], final: dict[str, FinalDecision]
) -> PaperFlow:
    value = {paper: item.decision.decision for paper, item in final.items()}
    agent_removed = [p for p in library if p in agent and agent[p].decision == "exclude"]
    removed = set(agent_removed)
    after_agent = [p for p in library if p not in removed]
    person_removed = [p for p in after_agent if value.get(p) == "exclude"]
    restored = [p for p in agent_removed if value.get(p) != "exclude"]
    return PaperFlow(
        library=_bucket("library", "Papers in the library", library),
        agent_screened=_bucket(
            "agent_screened", "Screened by the agent", [p for p in library if p in agent]
        ),
        agent_removed=_bucket("agent_removed", "Removed by the agent", agent_removed),
        after_agent=_bucket("after_agent", "Left after the agent", after_agent),
        person_removed=_bucket("person_removed", "Taken off by a person", person_removed),
        person_restored=_bucket("person_restored", "Put back by a person", restored),
        after_person=_bucket(
            "after_person", "Left after a person", [p for p in library if value.get(p) != "exclude"]
        ),
        included=_bucket("included", "Included", [p for p in library if value.get(p) == "include"]),
        unsure=_bucket("unsure", "Unsure", [p for p in library if value.get(p) == "unsure"]),
        undecided=_bucket("undecided", "Not decided yet", [p for p in library if p not in value]),
    )


def _exclusion_reasons(
    final: dict[str, FinalDecision], protocol: Protocol | None
) -> tuple[Bucket, ...]:
    labels = {MANUAL: "Another reason, written by a person"}
    if protocol is not None:
        labels |= {c.id: c.text for c in (*protocol.inclusion, *protocol.exclusion)}
    papers: dict[str, list[str]] = {}
    for paper, item in final.items():
        if item.decision.decision == "exclude":
            for criterion in dict.fromkeys(c.strip() for c in item.decision.criterion.split(",")):
                papers.setdefault(criterion, []).append(paper)
    ordered = sorted(papers.items(), key=lambda row: (-len(row[1]), row[0]))
    return tuple(_bucket(c, labels.get(c, c), ids) for c, ids in ordered)


def _deciders(agent: dict[str, Decision], final: dict[str, FinalDecision]) -> tuple[Bucket, ...]:
    groups: dict[str, list[str]] = {"agent": [], "agreed": [], "changed": [], "person": []}
    for paper, item in final.items():
        if item.source == "agent":
            groups["agent"].append(paper)
        elif paper not in agent:
            groups["person"].append(paper)
        elif agent[paper].decision == item.decision.decision:
            groups["agreed"].append(paper)
        else:
            groups["changed"].append(paper)
    return (
        _bucket("agent", "The agent alone", groups["agent"]),
        _bucket("agreed", "The agent, and a person agreed", groups["agreed"]),
        _bucket("changed", "The agent, and a person changed it", groups["changed"]),
        _bucket("person", "A person alone", groups["person"]),
    )


def _years(papers: list[PaperRecord], included: set[str]) -> tuple[YearCount, ...]:
    by_year: dict[str, list[str]] = {}
    for paper in papers:
        by_year.setdefault(str(paper.year) if paper.year else UNKNOWN_YEAR, []).append(paper.id)
    # the unknown bucket goes last, whatever the digits sort to
    ordered = sorted(by_year, key=lambda year: (year == UNKNOWN_YEAR, year))
    return tuple(
        YearCount(
            year=year,
            library=_bucket("library", "In the library", by_year[year]),
            included=_bucket("included", "Included", [p for p in by_year[year] if p in included]),
        )
        for year in ordered
    )


def _source_key(paper: PaperRecord) -> tuple[str, str]:
    kind = paper.found_via.split(":", 1)[0]
    if kind == "search":
        return f"search:{paper.source}", f"Search: {paper.source}"
    if kind == "snowball":
        return "snowball", "Citation searching"
    if kind == "import":  # an imported database export (H8-2)
        return f"import:{paper.source}", f"Imported: {paper.source}"
    return "upload", "Uploaded"


def _sources(papers: list[PaperRecord]) -> tuple[Bucket, ...]:
    labels: dict[str, str] = {}
    groups: dict[str, list[str]] = {}
    for paper in papers:
        key, label = _source_key(paper)
        labels[key] = label
        groups.setdefault(key, []).append(paper.id)
    ordered = sorted(groups, key=lambda key: (-len(groups[key]), key))
    return tuple(_bucket(key, labels[key], groups[key]) for key in ordered)


def _answer_charts(
    answers: dict[str, dict[str, FinalAnswer]], protocol: Protocol | None
) -> tuple[QuestionChart, ...]:
    if protocol is None:
        return ()
    charts = []
    for question in protocol.extract_questions:
        if question.answer_type == "category":
            choices = list(question.categories)
        elif question.answer_type == "yes_no":
            choices = ["yes", "no"]
        else:
            continue
        groups: dict[str, list[str]] = {choice: [] for choice in choices}
        for paper, row in answers.items():
            if question.id in row:
                answer = row[question.id].answer
                key = answer.answer if answer.found else NOT_REPORTED
                groups.setdefault(key, []).append(paper)
        charts.append(
            QuestionChart(
                question_id=question.id,
                text=question.text,
                answer_type=question.answer_type,
                buckets=tuple(_bucket(key, key, ids) for key, ids in groups.items()),
            )
        )
    return tuple(charts)


def _quote_checks(answers: dict[str, dict[str, FinalAnswer]]) -> tuple[Bucket, ...]:
    counts = dict.fromkeys(QUOTE_CHECKS, 0)
    papers: dict[str, dict[str, None]] = {key: {} for key in QUOTE_CHECKS}
    for paper, row in answers.items():
        for item in row.values():
            if item.answer.found:
                key = item.answer.quote_check or "unchecked"
                counts[key] += 1
                papers[key][paper] = None
    return tuple(
        Bucket(key=key, label=label, count=counts[key], paper_ids=tuple(papers[key]))
        for key, label in QUOTE_CHECKS.items()
    )


def insights(store: ProjectStore) -> Insights:
    """The flow and chart data of ``store``'s review as it stands."""
    final = shown_final_decisions(store)  # no hidden agent verdict (H3-6, H8-4)
    protocol = _adopted(store)
    library = store.list_papers()
    papers = [store.read_paper(paper) for paper in library]
    agent = shown_agent_decisions(store)
    answers = final_answers(store)
    flow = _flow(library, agent, final)
    return Insights(
        protocol_version=store.meta.protocol_version,
        identification=identification(store),
        flow=flow,
        exclusion_reasons=_exclusion_reasons(final, protocol),
        deciders=_deciders(agent, final),
        years=_years(papers, set(flow.included.paper_ids)),
        sources=_sources(papers),
        answers=_answer_charts(answers, protocol),
        quote_checks=_quote_checks(answers),
    )
