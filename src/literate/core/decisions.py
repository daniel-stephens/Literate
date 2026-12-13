"""Screening decisions at ``filter``: the agent's drafts and the people's decisions (SPEC §3.8).

Both are :class:`~literate.core.models.Decision` records in ``decisions.jsonl``. The filter agent's
decisions are by :data:`FILTER_AGENT` and carry the checklist they were derived from; a person's
are by their id, with confidence 1.0. :func:`latest_agent_decisions` and
:func:`latest_human_decisions` give each paper's current one of each; :func:`human_decision` checks
a person's decision before it is written.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.machine import RESERVED_APPROVERS, ApprovalError, require_human
from literate.core.models import MAX_DECISION_NOTE, Decision
from literate.core.protocol import Protocol
from literate.core.review_types import DECISION_VALUES, get_bundle
from literate.core.stages import CHECKPOINTS
from literate.core.store import ProjectStore
from literate.core.versions import screening_versions

FILTER = "filter"
FILTER_AGENT = "filter-agent"
"""The ``by`` on the filter agent's decisions."""
FULLTEXT = "filter.fulltext"
"""The full-text screening checkpoint of a systematic review (H8-3)."""
FULLTEXT_AGENT = "fulltext-agent"
"""The ``by`` on the full-text agent's decisions (H8-3)."""
SCREENING_AGENTS: dict[str, str] = {FILTER: FILTER_AGENT, FULLTEXT: FULLTEXT_AGENT}
"""The agent whose decisions count at each screening checkpoint."""
OTHER = "other"
"""The criterion of a full-text exclusion for a reason outside the protocol's exclusion criteria;
the reason text says what it is (H8-0, contract C3). Reports *not retrieved* are not exclusions:
they are :class:`~literate.core.models.Retrieval` records."""
MANUAL = "manual"
"""The criterion of a person's decision whose reason is outside the protocol's criteria."""
UNSCREENED = "unscreened"
"""The criterion of the filter agent's ``unsure`` on a paper it could not screen (H7-1); a person
always checks such a decision."""
MAX_REASON = 1000
MAX_NOTE = MAX_DECISION_NOTE


class DecisionError(ValueError):
    """A person's decision that cannot be recorded; nothing was written."""


def _agent_of(stage: str) -> str:
    try:
        return SCREENING_AGENTS[stage]
    except KeyError:
        raise ValueError(
            f"{stage!r} is not a screening checkpoint; expected one of {sorted(SCREENING_AGENTS)}"
        ) from None


def latest_agent_decisions(store: ProjectStore, stage: str = FILTER) -> dict[str, Decision]:
    """Each paper's current agent decision at screening checkpoint ``stage``, by paper id.

    Current means by that checkpoint's agent (:data:`SCREENING_AGENTS`), for the adopted protocol
    version, and recorded after the latest send-back of ``stage`` (a send-back asks for a new
    screening). The newest one wins.

    Raises:
        ValueError: ``stage`` is not a screening checkpoint.
    """
    agent = _agent_of(stage)
    versions = screening_versions(store)
    sent_back = [
        e.time for e in store.read("events") if e.kind == "stage.send_back" and e.stage == stage
    ]
    since = sent_back[-1] if sent_back else None
    current: dict[str, Decision] = {}
    for decision in store.read("decisions"):
        if (
            decision.stage == stage
            and decision.by == agent
            and decision.protocol_version in versions
            and (since is None or decision.time > since)
        ):
            current[decision.paper_id] = decision
    return current


def latest_human_decisions(store: ProjectStore, stage: str = FILTER) -> dict[str, Decision]:
    """Each paper's newest decision by a person at ``stage`` for the adopted protocol version.

    A send-back does not void them: it asks the agent, not the person, to look again.

    Raises:
        ValueError: ``stage`` is not a screening checkpoint.
    """
    _agent_of(stage)
    versions = screening_versions(store)
    current: dict[str, Decision] = {}
    for decision in store.read("decisions"):
        if (
            decision.stage == stage
            and decision.protocol_version in versions
            and is_person(decision.by)
        ):
            current[decision.paper_id] = decision
    return current


class FinalDecision(BaseModel):
    """A paper's decision as it stands: a person's if any, else the agent's."""

    model_config = ConfigDict(frozen=True)

    decision: Decision
    source: Literal["person", "agent"]


def final_decisions(store: ProjectStore, stage: str = FILTER) -> dict[str, FinalDecision]:
    """Each decided library paper's final decision at ``stage``, in library order.

    A person's latest decision wins over the agent's current one, whether it confirms or
    overturns it; a paper with neither is left out. At ``filter.fulltext`` only the current
    :func:`fulltext_candidates` count, less the papers whose report was :func:`not_retrieved`: a
    paper excluded at title/abstract after a go-back, or whose report is gone, has no full-text
    decision that counts.
    """
    agent = latest_agent_decisions(store, stage)
    human = latest_human_decisions(store, stage)
    if stage == FULLTEXT:  # only papers still going to full text, with a report to read (C3, C4)
        eligible = set(fulltext_candidates(store)) - not_retrieved(store)
        agent = {p: d for p, d in agent.items() if p in eligible}
        human = {p: d for p, d in human.items() if p in eligible}
    final: dict[str, FinalDecision] = {}
    for paper in store.list_papers():
        if paper in human:
            final[paper] = FinalDecision(decision=human[paper], source="person")
        elif paper in agent:
            final[paper] = FinalDecision(decision=agent[paper], source="agent")
    return final


def last_screening_stage(store: ProjectStore) -> str:
    """The screening checkpoint whose inclusions the review goes on with: ``filter.fulltext`` once
    a review type that uses it has reached it, ``filter`` otherwise.

    A systematic project that passed ``filter`` before full-text screening existed never entered
    ``filter.fulltext``; its inclusions stay those of ``filter``, so it is unchanged (H8-0). A
    project gone back before ``filter.fulltext`` uses ``filter``'s too, until full text is
    reached again. A project at ``filter.fulltext`` or beyond uses the full-text decisions, and
    approving
    ``filter.fulltext`` requires every candidate to be decided
    (:mod:`literate.core.screening_checks`).
    """
    used = get_bundle(store.meta.settings_bundle).checkpoints
    if FULLTEXT not in used:
        return FILTER
    current = store.meta.current_stage
    if current != "done" and CHECKPOINTS.index(current) < CHECKPOINTS.index(FULLTEXT):
        return FILTER  # back before full text (a go-back): title/abstract's inclusions hold
    entered = any(
        e.kind.startswith("stage.") and e.data.get("current_stage") == FULLTEXT
        for e in store.read("events")
    )
    return FULLTEXT if entered else FILTER


def included_papers(store: ProjectStore, stage: str | None = None) -> list[str]:
    """The library papers whose final decision at ``stage`` is ``include``, in library order.

    ``stage`` defaults to :func:`last_screening_stage`, so the papers the review goes on with are
    the full-text inclusions in a systematic review and the ``filter`` inclusions otherwise.
    """
    at = stage or last_screening_stage(store)
    return [p for p, f in final_decisions(store, at).items() if f.decision.decision == "include"]


def not_retrieved(store: ProjectStore) -> set[str]:
    """Papers whose newest :class:`~literate.core.models.Retrieval` record says their report was
    not retrieved (PRISMA 2020: not assessed, and not an exclusion)."""
    latest: dict[str, str] = {}
    for record in store.read("retrievals"):
        latest[record.paper_id] = record.status
    return {paper for paper, status in latest.items() if status == "not_retrieved"}


def fulltext_candidates(store: ProjectStore) -> list[str]:
    """The papers that go on to full-text screening, in library order: those whose final
    title/abstract decision is ``include`` or ``unsure`` (H8-0, contract C3: uncertain records go
    on to full text). A paper no longer included after a go-back drops out."""
    return [
        p for p, f in final_decisions(store, FILTER).items() if f.decision.decision != "exclude"
    ]


def confirmation(decision: Decision, by: str) -> Decision:
    """A person's decision that confirms the agent's ``decision``: same value and criterion.

    Raises:
        DecisionError: ``by`` is not a person's id, ``decision`` is not the agent's, or the agent
            could not screen the paper (:data:`UNSCREENED`: there is nothing to confirm).
    """
    require_person(by)
    if decision.by != SCREENING_AGENTS.get(decision.stage):
        raise DecisionError(f"{decision.paper_id}: only the agent's decision can be confirmed")
    if decision.criterion == UNSCREENED:
        raise DecisionError(
            f"{decision.paper_id}: the agent could not screen this paper; decide it yourself"
        )
    reason = f"confirmed: {decision.reason}"
    return Decision(
        paper_id=decision.paper_id,
        stage=decision.stage,
        decision=decision.decision,
        criterion=decision.criterion,
        reason=reason if len(reason) <= MAX_REASON else reason[: MAX_REASON - 1] + "…",
        confidence=1.0,
        by=by,
        protocol_version=decision.protocol_version,
    )


def human_decision(
    store: ProjectStore,
    protocol: Protocol,
    paper_id: str,
    decision: str,
    criterion: str,
    reason: str,
    by: str,
    note: str | None = None,
    stage: str = FILTER,
) -> Decision:
    """A person's decision on ``paper_id`` at screening checkpoint ``stage``, checked against the
    library and ``protocol``.

    ``criterion`` is one or more protocol criterion ids joined by commas, or :data:`MANUAL`; at
    ``filter.fulltext`` it may also be :data:`OTHER`, with the reason saying what it is.
    ``note`` is the person's own thinking on the paper; whitespace is collapsed and a blank note
    is none.

    Raises:
        DecisionError: an unknown paper or decision value, a criterion id not in the protocol, a
            blank or over-long reason, a note over :data:`MAX_NOTE` characters, or ``by`` is not
            a human id.
    """
    require_person(by)
    _agent_of(stage)
    if not store.has_paper(paper_id):
        raise DecisionError(f"no paper {paper_id!r} in the library")
    if decision not in DECISION_VALUES:
        raise DecisionError(
            f"decision must be one of {', '.join(DECISION_VALUES)}, not {decision!r}"
        )
    ids = [part.strip() for part in criterion.split(",")]
    known = {c.id for c in (*protocol.inclusion, *protocol.exclusion)}
    free = [MANUAL, OTHER] if stage == FULLTEXT else [MANUAL]
    free_text = len(ids) == 1 and ids[0] in free
    if not free_text and (not all(ids) or any(i not in known for i in ids)):
        allowed = ", ".join(sorted(known)) or "none"
        raise DecisionError(
            f"criterion {criterion!r} must be protocol criterion ids joined by commas "
            f"({allowed}) or {MANUAL!r}"
        )
    text = " ".join(reason.split())
    if not text:
        raise DecisionError("the reason must not be blank")
    if len(text) > MAX_REASON:
        raise DecisionError(f"the reason is longer than {MAX_REASON} characters")
    note_text = " ".join((note or "").split()) or None
    if note_text is not None and len(note_text) > MAX_NOTE:
        raise DecisionError(f"the note is longer than {MAX_NOTE} characters")
    return Decision(
        paper_id=paper_id,
        stage=stage,
        decision=decision,  # type: ignore[arg-type]  # checked against DECISION_VALUES above
        criterion=",".join(ids),
        reason=text,
        confidence=1.0,
        by=by,
        protocol_version=store.meta.protocol_version,
        note=note_text,
    )


def require_person(by: str) -> None:
    """Refuse ``by`` unless it names a person who may record a screening decision.

    Raises:
        DecisionError: ``by`` is not a human id (see
            :func:`~literate.core.machine.require_human`), or is an agent's or the CLI's id.
    """
    try:
        require_human(by, "a screening decision")
    except ApprovalError as exc:
        raise DecisionError(str(exc)) from exc
    if not is_person(by):
        raise DecisionError(f"a screening decision needs a person's id, got {by!r}")


def is_person(by: str) -> bool:
    """Whether ``by`` names a person: not a reserved id, an agent (``…-agent``) or the CLI."""
    return by not in RESERVED_APPROVERS and not by.endswith("-agent") and by != "literate-cli"
