"""Full-text screening in a systematic review: retrieval, reasons, studies and counts (H8-3).

PRISMA 2020 (Page et al., BMJ 2021;372:n71, flow diagram and item 16) screens records by title and
abstract (``filter``), then seeks each remaining report and assesses its full text
(``filter.fulltext``). A report that could not be obtained is *not retrieved*, which is not an
exclusion (:class:`~literate.core.models.Retrieval`). A report excluded at full text names exactly
one reason: :func:`exclusion_reason` takes the first criterion that excludes it in protocol order
(exclusion criteria that are met, then inclusion criteria that are not; H8-12), or
:data:`~literate.core.decisions.OTHER` with the person's text when no protocol criterion applies.
The methods state this priority order.

Several reports of one study (a preprint, a conference and a journal version) are linked into one
:class:`~literate.core.models.Study` (PRISMA 2020 glossary): a report of an included study is an
included report, unless a person excluded that report, and the review reads the study once
(:func:`review_papers`).

The screening ``stage`` is a parameter of the person's actions, so independent screening (H8-4)
can reuse them.
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from literate.core.decisions import (
    FULLTEXT,
    OTHER,
    DecisionError,
    FinalDecision,
    confirmation,
    final_decisions,
    fulltext_candidates,
    human_decision,
    included_papers,
    latest_agent_decisions,
    latest_human_decisions,
    require_person,
)
from literate.core.gates import approval_check
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Decision, Retrieval, Study, utcnow
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.screening import (
    SCREENING_OUTPUT_SCHEMA,
    Screening,
    criterion_ids,
    screening_output_rules,
)
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.core.studies import studies

RetrievalState = Literal["retrieved", "not_retrieved", "waiting"]
MAX_OTHER = 1000


def fulltext_output_schema() -> dict[str, Any]:
    """The full-text agent's output: the screening checklist, plus ``other_reason`` (text, or
    ``null``) for a reason to exclude that no protocol criterion covers."""
    schema = copy.deepcopy(SCREENING_OUTPUT_SCHEMA)
    schema["properties"]["other_reason"] = {
        "type": ["string", "null"],
        "maxLength": MAX_OTHER,
        "pattern": r"\S",
    }
    schema["required"] = [*schema["required"], "other_reason"]
    return schema


def fulltext_output_rules(protocol: Protocol) -> dict[str, Any]:
    """Output rules the runtime checks after the schema: every checklist id is a criterion of
    ``protocol``, every criterion is judged, and ``excluded_by`` agrees with the verdicts
    (:func:`~literate.core.screening.screening_output_rules`). A breach gets a correction turn
    (H6-1)."""
    ids = criterion_ids(protocol)
    named = screening_output_rules(protocol)
    return {
        "type": "object",
        "allOf": named["allOf"],
        "properties": {
            "checks": {
                "type": "array",
                "items": {"properties": {"id": {"enum": ids}}},
                "allOf": [{"contains": {"properties": {"id": {"const": i}}}} for i in ids],
            },
            **named["properties"],
        },
    }


def exclusion_reason(screening: Screening, other: str | None) -> tuple[str, str, str]:
    """``(decision, criterion, reason)`` at full text from a checked checklist and the agent's
    ``other`` reason: an exclusion names exactly one reason, the first excluding criterion in
    protocol order (a met exclusion criterion before a failed inclusion one,
    :func:`~literate.core.screening.decide`), else :data:`OTHER` with ``other`` as its reason."""
    if screening.decision == "exclude":
        first = screening.criterion.split(",")[0]
        return "exclude", first, screening.reason
    if other is not None and other.strip():
        return "exclude", OTHER, " ".join(other.split())
    return screening.decision, screening.criterion, screening.reason


def retrievals(store: Store) -> dict[str, Retrieval]:
    """Each paper's newest retrieval record, by paper id."""
    return {r.paper_id: r for r in store.read("retrievals")}


def has_text(store: Store, paper_id: str) -> bool:
    """Whether ``paper_id`` has page text to read."""
    try:
        return any(p.text.strip() for p in store.read_pages(paper_id))
    except UnknownRecordError:
        return False


def retrieval_state(
    store: Store, paper_id: str, records: dict[str, Retrieval] | None = None
) -> RetrievalState:
    """``not_retrieved`` when the newest record says so; ``retrieved`` with page text or a
    ``retrieved`` record; else ``waiting`` for its PDF (C4). ``records`` is :func:`retrievals`
    read once by a caller that asks about many papers (#398); it is read here otherwise."""
    record = (retrievals(store) if records is None else records).get(paper_id)
    if record is not None and record.status == "not_retrieved":
        return "not_retrieved"
    if (record is not None and record.status == "retrieved") or has_text(store, paper_id):
        return "retrieved"
    return "waiting"


def _require_stage(store: Store, stage: str) -> None:
    machine = StageMachine(store)
    if machine.current_checkpoint != stage:
        raise TransitionError(
            f"full-text screening happens at {stage}; the project is at "
            f"{machine.current_checkpoint} ({machine.status})"
        )


def _require_candidate(store: Store, paper_id: str) -> None:
    if not store.has_paper(paper_id):
        raise DecisionError(f"no paper {paper_id!r} in the library")
    if paper_id not in fulltext_candidates(store):
        raise DecisionError(f"{paper_id} was excluded at title and abstract: it is not sought")


def _require_readable(store: Store, paper_id: str) -> None:
    """Refuse a full-text decision on a report that is marked not retrieved (an input error) or
    still waiting for its full text (a state the person can change: upload it or mark it)."""
    state = retrieval_state(store, paper_id)
    if state == "not_retrieved":
        raise DecisionError(f"{paper_id} is marked not retrieved: it cannot be assessed")
    if state == "waiting":
        raise TransitionError(
            f"{paper_id} is waiting for its full text: add its PDF, or mark it not retrieved, "
            "before deciding on it"
        )


def record_retrieval(
    store: Store,
    paper_id: str,
    status: Literal["retrieved", "not_retrieved"],
    reason: str,
    by: str,
    stage: str = FULLTEXT,
) -> Retrieval:
    """A person marks a sought report not retrieved (or retrieved after all), with a reason.

    Raises:
        DecisionError: ``by`` is not a person, the paper is not sought, or the reason is blank.
        TransitionError: the project is not at ``stage``. Nothing is written.
    """
    require_person(by)
    _require_stage(store, stage)
    _require_candidate(store, paper_id)
    text = " ".join(reason.split())
    if not text or len(text) > 1000:
        raise DecisionError("the reason must be between 1 and 1000 characters")
    record = Retrieval(paper_id=paper_id, status=status, reason=text, by=by)
    store.append("retrievals", record)
    return record


def _protocol(store: Store) -> Protocol:
    version = store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    return protocol_from_yaml(store.read_version("protocol", version))


def decide_fulltext(
    store: Store,
    paper_id: str,
    decision: str,
    criterion: str,
    reason: str,
    by: str,
    note: str | None = None,
    stage: str = FULLTEXT,
) -> Decision:
    """Record a person's full-text decision on a sought report that has its full text.

    An exclusion names exactly one reason: one protocol criterion id, or :data:`OTHER` with the
    reason saying what it is.

    Raises:
        DecisionError: as :func:`~literate.core.decisions.human_decision`, or the paper is not
            sought, is marked not retrieved, or an exclusion names no single reason.
        TransitionError: the project is not at ``stage``, or the report is still waiting for
            its full text (H8-11). Nothing is written.
    """
    require_person(by)
    _require_stage(store, stage)
    _require_candidate(store, paper_id)
    _require_readable(store, paper_id)
    protocol = _protocol(store)
    if decision == "exclude":
        ids = [i.strip() for i in criterion.split(",")]
        if len(ids) != 1 or ids[0] not in [*criterion_ids(protocol), OTHER]:
            raise DecisionError(
                "a full-text exclusion names exactly one reason: one protocol criterion id or "
                f"{OTHER!r} with the reason in words"
            )
    record = human_decision(
        store, protocol, paper_id, decision, criterion, reason, by, note=note, stage=stage
    )
    from literate.core.dual import record_screens  # dual imports this module's callers

    return record_screens(store, [record])[0]  # the server sets blind (H8-4)


def confirm_fulltext(
    store: Store, paper_ids: list[str], by: str, stage: str = FULLTEXT
) -> list[Decision]:
    """Confirm the agent's current full-text decisions on ``paper_ids`` as the person's.

    Raises:
        DecisionError: a paper is not sought, is marked not retrieved, has no current agent
            decision or cannot be confirmed (:func:`~literate.core.decisions.confirmation`), or
            ``by`` is not a person.
        TransitionError: the project is not at ``stage``, or a report is still waiting for its
            full text. Nothing is written.
    """
    require_person(by)
    _require_stage(store, stage)
    from literate.core.dual import refuse_confirmation

    refuse_confirmation(store)  # a two-reviewer review screens blind (H8-4)
    agent = latest_agent_decisions(store, stage)
    for paper in paper_ids:
        _require_candidate(store, paper)
        _require_readable(store, paper)
    missing = [p for p in paper_ids if p not in agent]
    if missing:
        raise DecisionError(f"no current agent decision to confirm for {missing[0]}")
    records = [confirmation(agent[p], by) for p in dict.fromkeys(paper_ids)]
    for record in records:
        store.append("decisions", record)
    return records


def link_reports(
    store: Store,
    report_ids: list[str],
    primary: str,
    by: str,
    stage: str = FULLTEXT,
) -> Study:
    """Link several reports of one study (C5); the study's id is its primary report's id.

    A report already in another linked study moves to this one; a study's design, if any, is
    kept. A link never separates reports a person linked unless they ask for it (#772): when
    the link would replace the record of the study under ``primary``'s id and leaves out other
    reports of that study, it is refused, naming them; they are added to the link or taken out
    first (:func:`unlink_reports`). A link whose primary report is in a study recorded under
    another report's id moves that report alone, and the reports it leaves stay linked.

    Raises:
        DecisionError: ``by`` is not a person, fewer than two distinct reports, an unknown paper,
            ``primary`` is not one of them, or the link would separate reports of the primary
            report's study.
        TransitionError: the project is not at ``stage``. Nothing is written.
    """
    require_person(by)
    _require_stage(store, stage)
    ids = list(dict.fromkeys(report_ids))
    if len(ids) < 2:
        raise DecisionError("a study links at least two reports")
    unknown = [p for p in ids if not store.has_paper(p)]
    if unknown:
        raise DecisionError(f"no paper {unknown[0]!r} in the library")
    if primary not in ids:
        raise DecisionError(f"the primary report {primary!r} must be one of the linked reports")
    before = studies(store).get(primary)
    if before is not None and primary not in before.report_ids:
        # the id is held by a study this report left earlier, which kept it (#758): a record
        # under the same id would replace that study and unlink its reports
        _rehome(store, before, by)
        before = None
    if before is not None:
        left = [r for r in before.report_ids if r not in ids]
        if left:  # a record under this id would replace the study and unlink them
            raise DecisionError(
                f"this link would take {_titles(store, left)} out of the study they are linked "
                f"in with {_titles(store, [primary])}: add them to the link, or unlink them first"
            )
    # the design comes from the study under this id, or else from the study the primary report is
    # in now when the link takes in all of its reports (it was recorded under another of them,
    # for instance after its primary report was taken out: #795)
    source = before
    if source is None:
        holding = next((s for s in studies(store).values() if primary in s.report_ids), None)
        if holding is not None and set(holding.report_ids) <= set(ids):
            source = holding
    design = source.design if source is not None else None
    reason = source.design_reason if source is not None else None
    study = Study(
        study_id=primary,
        report_ids=ids,
        primary_report=primary,
        design=design,
        design_reason=reason,
        by=by,
    )
    store.append("studies", study)
    return study


def _titles(store: Store, papers: list[str]) -> str:
    """The papers by title, for a message a person reads: ``"A" (p-1) and "B" (p-2)``."""
    named = [f'"{store.read_paper(p).title}" ({p})' for p in papers]
    return " and ".join([", ".join(named[:-1]), named[-1]] if len(named) > 1 else named)


def unlink_reports(
    store: Store, report_ids: list[str], by: str, stage: str = FULLTEXT
) -> list[Study]:
    """Take reports out of the linked studies they are in: each becomes a study of its own.

    The other reports of a study stay linked to each other; when the study's primary report is
    taken out, the rest are recorded again under the id of the first of them, with the study's
    design. Records are appended, never edited.

    Raises:
        DecisionError: ``by`` is not a person, no report is named, an unknown paper, or a report
            that is not linked to another.
        TransitionError: the project is not at ``stage``. Nothing is written.
    """
    require_person(by)
    _require_stage(store, stage)
    ids = list(dict.fromkeys(report_ids))
    if not ids:
        raise DecisionError("name at least one report to unlink")
    unknown = [p for p in ids if not store.has_paper(p)]
    if unknown:
        raise DecisionError(f"no paper {unknown[0]!r} in the library")
    now = {r: s for s in studies(store).values() for r in s.report_ids}
    alone = [p for p in ids if len(now[p].report_ids) < 2]
    if alone:
        raise DecisionError(f"{_titles(store, alone)} is not linked to another report")
    written: list[Study] = []
    for paper in ids:
        study = next(s for s in studies(store).values() if paper in s.report_ids)
        rest = [r for r in study.report_ids if r != paper]
        if study.study_id == paper and rest:
            # its id goes with it: the others are one study under the first of them
            held = studies(store).get(rest[0])
            if held is not None and rest[0] not in held.report_ids:
                _rehome(store, held, by)
            keep = {"study_id": rest[0], "report_ids": rest, "primary_report": rest[0]}
            store.append("studies", study.model_copy(update={**keep, "by": by, "time": utcnow()}))
        holder = studies(store).get(paper)
        if holder is not None and paper not in holder.report_ids:
            _rehome(store, holder, by)  # the id is held by a study this report left earlier
        single = Study(study_id=paper, report_ids=[paper], primary_report=paper, by=by)
        store.append("studies", single)
        written.append(single)
    return written


def _rehome(store: Store, study: Study, by: str) -> None:
    """Record ``study`` again under the id of its current primary report, so its old id is free.

    A study keeps the id of the report that was its primary when it was linked, also after that
    report moves to another study. Before that id is given to a new link, the study that still
    holds it is written under its own primary report's id, with the same reports and design.
    If that id is in turn held by another study its report left, that one moves first.
    """
    holder = studies(store).get(study.primary_report)
    if holder is not None and study.primary_report not in holder.report_ids:
        _rehome(store, holder, by)
    moved = {"study_id": study.primary_report, "by": by, "time": utcnow()}  # who moved it, and when
    store.append("studies", study.model_copy(update=moved))


def _included_studies(store: Store, included: list[str]) -> list[Study]:
    chosen = set(included)
    return [s for s in studies(store).values() if chosen & set(s.report_ids)]


def review_papers(store: Store) -> list[str]:
    """The papers the review reads: one report per included study, in library order; a report
    marked not retrieved is left out.

    The study's primary report when it is included, else its first included report. With no
    linked studies this is :func:`~literate.core.decisions.included_papers`, so a scoping review
    is unchanged.
    """
    gone = {p for p, r in retrievals(store).items() if r.status == "not_retrieved"}
    included = [p for p in included_papers(store) if p not in gone]
    keep = set()
    for study in _included_studies(store, included):
        if study.primary_report in included:
            keep.add(study.primary_report)
        else:
            keep.add(next(p for p in included if p in study.report_ids))
    return [p for p in included if p in keep]


class FulltextCounts(BaseModel):
    """The full-text boxes of the PRISMA 2020 flow diagram (item 16a)."""

    model_config = ConfigDict(frozen=True)

    sought: int
    """Reports sought: title/abstract ``include`` or ``unsure``."""
    not_retrieved: int
    assessed: int
    """Sought reports, not marked not retrieved, with a full-text decision or of an included
    study."""
    excluded: dict[str, int]
    """Reports excluded at full text, by reason (criterion id or ``other``), in protocol order."""
    unsure: int
    """Assessed reports whose final decision is still ``unsure``."""
    undecided: int
    """Sought reports, not marked not retrieved, with no full-text decision yet: some have their
    text and some wait for it (the ``retrieval`` state ``waiting`` means only the latter)."""
    included_reports: int
    included_studies: int


Finals = dict[str, FinalDecision]
"""Final full-text decisions by paper, as :func:`~literate.core.decisions.final_decisions` gives
them, or fewer: :func:`~literate.core.dual.shown_final_decisions` leaves out hidden verdicts."""


def report_states(
    store: Store, final: Finals | None = None, candidates: list[str] | None = None
) -> tuple[list[str], dict[str, str], set[str]]:
    """Candidates; each one's state (``not_retrieved``; ``include`` for a report of an included
    study unless a person excluded that report, H8-11; else its final decision value or
    ``undecided``); and the reports of included studies.

    The one place a sought report's full-text state is worked out: :func:`fulltext_counts`,
    :func:`fulltext_exclusions` and :func:`~literate.core.prisma.prisma_2020` all read it, so
    their counts agree (H9-2). ``final`` defaults to every final full-text decision and
    ``candidates`` to :func:`~literate.core.decisions.fulltext_candidates`."""
    candidates = fulltext_candidates(store) if candidates is None else candidates
    final = final_decisions(store, FULLTEXT) if final is None else final
    records = retrievals(store)
    included = [
        p
        for p in candidates
        if p in final
        and final[p].decision.decision == "include"
        and (p not in records or records[p].status != "not_retrieved")
    ]
    in_study = {r for s in _included_studies(store, included) for r in s.report_ids}
    state: dict[str, str] = {}
    for paper in candidates:
        record = records.get(paper)
        person_excluded = (
            paper in final
            and final[paper].source == "person"
            and final[paper].decision.decision == "exclude"
        )
        if record is not None and record.status == "not_retrieved":
            state[paper] = "not_retrieved"
        elif paper in in_study and not person_excluded:
            state[paper] = "include"
        elif paper in final:
            state[paper] = final[paper].decision.decision
        else:
            state[paper] = "undecided"
    return candidates, state, in_study


def fulltext_counts(
    store: Store, final: Finals | None = None, candidates: list[str] | None = None
) -> FulltextCounts:
    """The full-text counts of a project: reports sought, not retrieved, assessed, excluded by
    reason, and the reports and studies included (PRISMA 2020 flow diagram).

    ``final`` defaults to every final full-text decision; a view a person reads passes
    :func:`~literate.core.dual.shown_final_decisions`, so a verdict hidden until the person's
    blind decision counts as undecided and leaks into no count (H8-15). ``candidates`` defaults
    to every sought report; the same view passes the reports it lists, so a paper whose
    title/abstract verdict is still hidden is counted nowhere (H9-2)."""
    candidates, state, _ = report_states(store, final, candidates)
    try:
        order = [*criterion_ids(_protocol(store)), OTHER]
    except TransitionError:
        order = [OTHER]
    excluded: dict[str, int] = {}
    for decision in fulltext_exclusions(store, final, candidates):
        excluded[decision.criterion] = excluded.get(decision.criterion, 0) + 1
    ranked = dict(sorted(excluded.items(), key=lambda kv: (_rank(order, kv[0]), kv[0])))
    included = [p for p in candidates if state[p] == "include"]
    return FulltextCounts(
        sought=len(candidates),
        not_retrieved=sum(1 for s in state.values() if s == "not_retrieved"),
        assessed=sum(1 for s in state.values() if s not in ("not_retrieved", "undecided")),
        excluded=ranked,
        unsure=sum(1 for s in state.values() if s == "unsure"),
        undecided=sum(1 for s in state.values() if s == "undecided"),
        included_reports=len(included),
        included_studies=len(_included_studies(store, included)),
    )


def fulltext_exclusions(
    store: Store, final: Finals | None = None, candidates: list[str] | None = None
) -> list[Decision]:
    """The final decisions of the reports excluded at full text, in library order: not marked not
    retrieved and not a report of an included study. ``final`` and ``candidates`` as in
    :func:`fulltext_counts`."""
    final = final_decisions(store, FULLTEXT) if final is None else final
    candidates, state, _ = report_states(store, final, candidates)
    return [final[p].decision for p in candidates if state[p] == "exclude"]


def _rank(order: list[str], reason: str) -> int:
    return order.index(reason) if reason in order else len(order)


@approval_check(FULLTEXT)
def every_report_settled(store: Store, by: str) -> str | None:
    """Refuse approving ``filter.fulltext`` while a sought report is neither marked not retrieved
    nor settled by a person as ``include`` or ``exclude`` (``human_checks: all``). The only
    exemption is another report of a linked study that has a report a person included: the
    person's link settles it. An agent's decision alone never settles a report."""
    candidates = fulltext_candidates(store)
    records = retrievals(store)
    human = latest_human_decisions(store, FULLTEXT)
    sought = [p for p in candidates if p not in records or records[p].status != "not_retrieved"]
    by_person = {p for p in sought if p in human and human[p].decision == "include"}
    linked = [s for s in studies(store).values() if len(s.report_ids) > 1]
    exempt = {r for s in linked if by_person & set(s.report_ids) for r in s.report_ids}
    open_ = [
        p for p in sought if p not in exempt and (p not in human or human[p].decision == "unsure")
    ]
    if not open_:
        return None
    shown = ", ".join(open_[:5]) + (", …" if len(open_) > 5 else "")
    return (
        f"filter.fulltext cannot be approved: {len(open_)} sought reports need a person's include "
        f"or exclude, or to be marked not retrieved ({shown})"
    )
