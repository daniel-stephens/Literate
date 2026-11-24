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
from literate.core.review_types import DECISION_VALUES
from literate.core.store import ProjectStore
from literate.core.versions import screening_versions

FILTER = "filter"
FILTER_AGENT = "filter-agent"
"""The ``by`` on the filter agent's decisions."""
MANUAL = "manual"
"""The criterion of a person's decision whose reason is outside the protocol's criteria."""
UNSCREENED = "unscreened"
"""The criterion of the filter agent's ``unsure`` on a paper it could not screen (H7-1); a person
always checks such a decision."""
MAX_REASON = 1000
MAX_NOTE = MAX_DECISION_NOTE


class DecisionError(ValueError):
    """A person's decision that cannot be recorded; nothing was written."""


def latest_agent_decisions(store: ProjectStore) -> dict[str, Decision]:
    """Each paper's current agent decision at ``filter``, by paper id.

    Current means by :data:`FILTER_AGENT`, for the adopted protocol version, and recorded after
    the latest send-back of ``filter`` (a send-back asks for a new screening). The newest one wins.
    """
    versions = screening_versions(store)
    sent_back = [
        e.time for e in store.read("events") if e.kind == "stage.send_back" and e.stage == FILTER
    ]
    since = sent_back[-1] if sent_back else None
    current: dict[str, Decision] = {}
    for decision in store.read("decisions"):
        if (
            decision.stage == FILTER
            and decision.by == FILTER_AGENT
            and decision.protocol_version in versions
            and (since is None or decision.time > since)
        ):
            current[decision.paper_id] = decision
    return current


def latest_human_decisions(store: ProjectStore) -> dict[str, Decision]:
    """Each paper's newest decision by a person at ``filter`` for the adopted protocol version.

    A send-back does not void them: it asks the agent, not the person, to look again.
    """
    versions = screening_versions(store)
    current: dict[str, Decision] = {}
    for decision in store.read("decisions"):
        if (
            decision.stage == FILTER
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


def final_decisions(store: ProjectStore) -> dict[str, FinalDecision]:
    """Each decided library paper's final decision, in library order.

    A person's latest decision wins over the agent's current one, whether it confirms or
    overturns it; a paper with neither is left out.
    """
    agent = latest_agent_decisions(store)
    human = latest_human_decisions(store)
    final: dict[str, FinalDecision] = {}
    for paper in store.list_papers():
        if paper in human:
            final[paper] = FinalDecision(decision=human[paper], source="person")
        elif paper in agent:
            final[paper] = FinalDecision(decision=agent[paper], source="agent")
    return final


def included_papers(store: ProjectStore) -> list[str]:
    """The library papers whose final decision is ``include``, in library order."""
    return [p for p, f in final_decisions(store).items() if f.decision.decision == "include"]


def confirmation(decision: Decision, by: str) -> Decision:
    """A person's decision that confirms the agent's ``decision``: same value and criterion.

    Raises:
        DecisionError: ``by`` is not a person's id, ``decision`` is not the agent's, or the agent
            could not screen the paper (:data:`UNSCREENED`: there is nothing to confirm).
    """
    require_person(by)
    if decision.by != FILTER_AGENT:
        raise DecisionError(f"{decision.paper_id}: only the agent's decision can be confirmed")
    if decision.criterion == UNSCREENED:
        raise DecisionError(
            f"{decision.paper_id}: the agent could not screen this paper; decide it yourself"
        )
    reason = f"confirmed: {decision.reason}"
    return Decision(
        paper_id=decision.paper_id,
        stage=FILTER,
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
) -> Decision:
    """A person's decision on ``paper_id``, checked against the library and ``protocol``.

    ``criterion`` is one or more protocol criterion ids joined by commas, or :data:`MANUAL`.
    ``note`` is the person's own thinking on the paper; whitespace is collapsed and a blank note
    is none.

    Raises:
        DecisionError: an unknown paper or decision value, a criterion id not in the protocol, a
            blank or over-long reason, a note over :data:`MAX_NOTE` characters, or ``by`` is not
            a human id.
    """
    require_person(by)
    if not store.has_paper(paper_id):
        raise DecisionError(f"no paper {paper_id!r} in the library")
    if decision not in DECISION_VALUES:
        raise DecisionError(
            f"decision must be one of {', '.join(DECISION_VALUES)}, not {decision!r}"
        )
    ids = [part.strip() for part in criterion.split(",")]
    known = {c.id for c in (*protocol.inclusion, *protocol.exclusion)}
    if ids != [MANUAL] and (not all(ids) or any(i not in known for i in ids)):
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
        stage=FILTER,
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
