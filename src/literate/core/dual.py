"""Independent blind screening and adjudication in a two-reviewer review (H8-4, contract C6).

Single-reviewer title/abstract screening misses relevant studies: in a crowd-based randomised
trial, single-reviewer screening missed 13% of relevant studies against 3% for dual screening
(Gartlehner et al., *J Clin Epidemiol* 2020;121:20-28). Cochrane's conduct standards (MECIR C39)
ask two people to judge eligibility independently. Literate has one local user, so a review type
with ``reviewers == 2`` (``systematic``) does the strongest thing one person and an agent can
honestly claim: the person screens every record **blind** to the agent's verdict, the agent
screens independently, and an adjudicator (the person, or a second named person) settles each
disagreement. The two screeners are not fully independent: the agent's screening guide is learned
from the same person's labels (H3-4), and the methods say so.

The rules, one mechanism for every read path:

* :func:`hidden_verdicts` names the papers whose agent verdict the person may not see yet. It
  generalises the H3-6 blind check (:func:`~literate.core.holdout.pending_check`), which holds in
  every review type, with the two-reviewer rule: no verdict is shown before the person's own
  decision on that paper and checkpoint exists. Every person-facing read (the stage view,
  Insights, the exports, the full-text state) leaves those verdicts out, through
  :func:`shown_agent_decisions` and :func:`shown_final_decisions`.
* The **server** sets :attr:`~literate.core.models.Decision.blind` (:func:`record_screens`), in a
  two-reviewer review only: a person's decision is blind when no verdict of the agent on that
  paper and checkpoint, under the criteria in force, was shown to them. Labels from calibration,
  the learning rounds and the blind check are blind by this rule. When a blind decision makes an
  existing verdict visible, a ``screening.revealed`` event is logged, once per paper and
  checkpoint; so is a verdict the agent writes on a paper already decided blind
  (:func:`record_verdict`, marked ``after_blind_decision``), which shows at once.
* Agreement compares the person's blind decision with the agent's decision **as it stood before
  the reveal** (:func:`agent_before_reveal`), so a re-screen after the reveal changes nothing.
* A disagreement is a blind decision and that agent decision that differ; ``unsure`` disagrees
  with both ``include`` and ``exclude``. A person's ``Decision(role="adjudicate")``
  (:func:`adjudicate`) settles it.
* Approving ``filter`` or ``filter.fulltext`` in a two-reviewer review is refused while a paper
  lacks a blind decision or a disagreement is unsettled (:func:`dual_ready`).
"""

from __future__ import annotations

import threading
import weakref
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, computed_field

# imported first so their full-text approval checks run before this module's
import literate.core.fulltext
import literate.core.screening_checks  # noqa: F401
from literate.core.calibration import agreement, cohen_kappa
from literate.core.decisions import (
    FILTER,
    FULLTEXT,
    OTHER,
    SCREENING_AGENTS,
    DecisionError,
    FinalDecision,
    final_decisions,
    fulltext_candidates,
    human_decision,
    is_person,
    latest_agent_decisions,
    latest_human_decisions,
    not_retrieved,
    require_person,
)
from literate.core.gates import approval_check
from literate.core.holdout import pending_check
from literate.core.machine import StageMachine, TransitionError
from literate.core.models import Decision, DecisionValue, Event
from literate.core.protocol import protocol_from_yaml
from literate.core.store_api import Store
from literate.core.studies import studies
from literate.core.versions import screening_versions

REVEALED = "screening.revealed"
"""The event logged when the agent's verdict on a paper is first shown to the person; ``stage`` is
the screening checkpoint and ``data`` holds ``paper_id``."""
BLIND_NOTE = "the agent's verdicts stay hidden until you decide each paper yourself (blind)"
"""What a submission summary says instead of the counts in a two-reviewer review."""


def screeners_text(reviewers: int, guide_adopted: bool = False) -> str:
    """Who screens each record, as the exports report it (PRISMA 2020 item 8, PRISMA-ScR item 9).

    ``reviewers`` is the settings bundle's count. Literate has one local user, so a two-reviewer
    review is one person screening blind against the agent with a person adjudicating, never two
    people (#430); the sentence says so rather than "2 reviewers". ``guide_adopted`` says whether
    a screening guide written from the person's labels was ever adopted: only then does the
    sentence say the agent learned from them (#444).
    """
    learns = (
        "the agent's screening guide learns from the same person's labels"
        if guide_adopted
        else "the second screener is the agent; no screening guide written from the person's "
        "labels was adopted"
    )
    if reviewers == 2:
        return (
            "Screeners (the review type's method): one person screens each record blind to the "
            "agent's verdict, the agent screens it independently, and a person adjudicates each "
            f"disagreement. This is not two independent people: {learns}. The counts say what "
            "was done."
        )
    return (
        "Screeners (the review type's method): the agent and one person, who checks the agent's "
        "verdicts with them in view; no record is screened independently by two people."
    )


def is_dual(store: Store) -> bool:
    """Whether the project's review type screens with two reviewers (``reviewers == 2``)."""
    return store.settings.reviewers == 2


def hidden_verdicts(store: Store, stage: str = FILTER) -> set[str]:
    """The papers whose current agent verdict at ``stage`` the person may not see yet.

    At ``filter``, an unlabelled paper of a pending blind check (H3-6), in every review type. In a
    two-reviewer review, at either screening checkpoint, every paper no person has decided yet.

    Raises:
        ValueError: ``stage`` is not a screening checkpoint.
    """
    agent = latest_agent_decisions(store, stage)
    human = latest_human_decisions(store, stage)
    hidden: set[str] = set()
    if stage == FILTER:
        hidden |= set(pending_check(store))
    if is_dual(store):
        hidden |= set(agent)
    return {p for p in hidden if p in agent and p not in human}


def shown_agent_decisions(store: Store, stage: str = FILTER) -> dict[str, Decision]:
    """:func:`~literate.core.decisions.latest_agent_decisions` less the hidden verdicts."""
    hidden = hidden_verdicts(store, stage)
    return {p: d for p, d in latest_agent_decisions(store, stage).items() if p not in hidden}


def shown_final_decisions(store: Store, stage: str = FILTER) -> dict[str, FinalDecision]:
    """:func:`~literate.core.decisions.final_decisions` less the papers whose only decision is a
    hidden agent verdict: to the person, such a paper is not decided yet."""
    hidden = hidden_verdicts(store, stage)
    return {p: f for p, f in final_decisions(store, stage).items() if p not in hidden}


def reveals(store: Store, stage: str = FILTER, *, after_blind: bool = True) -> dict[str, datetime]:
    """When the agent's verdict on each paper was first shown at ``stage`` (the first
    ``screening.revealed``) under the criteria in force: a reveal under criteria since changed
    does not count, as the person's decisions under them no longer do. ``after_blind=False``
    leaves out the showing of a verdict written after the blind decision
    (:func:`record_verdict`): that one says when a verdict became visible, not what the agent
    had said before the person decided."""
    versions = screening_versions(store)
    first: dict[str, datetime] = {}
    for event in store.read("events"):
        paper = event.data.get("paper_id")
        version = event.data.get("protocol_version")
        if (
            event.kind == REVEALED
            and event.stage == stage
            and isinstance(paper, str)
            and (version is None or version in versions)
            and (after_blind or not event.data.get("after_blind_decision"))
        ):
            first.setdefault(paper, event.time)
    return first


def _agent_record(store: Store, stage: str) -> list[Decision]:
    """Every agent decision at ``stage`` under the criteria in force, oldest first. A send-back
    voids the agent's current verdict but not the record of what it said before the person saw
    it, so send-backs are not applied here."""
    agent = SCREENING_AGENTS[stage]
    versions = screening_versions(store)
    return [
        d
        for d in store.read("decisions")
        if d.stage == stage and d.by == agent and d.protocol_version in versions
    ]


def agent_before_reveal(store: Store, stage: str = FILTER) -> dict[str, Decision]:
    """The agent's decision on each paper as it stood before the person saw it.

    The newest agent decision under the criteria in force recorded up to the paper's reveal,
    whatever send-backs came since; for a paper with no reveal yet, or whose verdict came only
    after the person decided, the first one. A re-screen after the reveal, including the re-run
    after a send-back, therefore never changes the comparison.

    The showing of a verdict written after the blind decision (:func:`record_verdict`) is not a
    cut-off here: such a paper is compared by the agent's first verdict, as before that event
    existed. After a send-back voided a verdict unseen, that is the voided one, the agent's
    independent view, and not the re-run's, which may already reflect the person's (a send-back
    note can name the paper). Where the agent had not reached the paper, its first verdict is
    the only one there is, and it may reflect the person's view in the same way.
    """
    shown = reveals(store, stage, after_blind=False)
    chosen: dict[str, Decision] = {}
    for d in _agent_record(store, stage):
        at = shown.get(d.paper_id)
        if d.paper_id not in chosen or (at is not None and d.time <= at):
            chosen[d.paper_id] = d
    return chosen


def _blind_screen(d: Decision, stage: str) -> bool:
    """Whether ``d`` is a person's blind screening decision at ``stage``, under any criteria: the
    one test of what counts as blind, for :func:`blind_decisions` and :func:`record_verdict`."""
    return d.stage == stage and d.blind and d.role == "screen" and is_person(d.by)


_BLIND: weakref.WeakKeyDictionary[Any, tuple[int, dict[str, dict[str, list[Decision]]]]] = (
    weakref.WeakKeyDictionary()
)
"""Per store object: the decisions cursor and every person's blind screen read up to it, by stage
and paper (#847). Kept current on each use, so it is never stale, only incomplete until read."""
_BLIND_LOCK = threading.Lock()


def _blind_screens(store: Store, stage: str) -> dict[str, list[Decision]]:
    """Each paper's blind screens by a person at ``stage``, under any criteria, read
    incrementally (:meth:`~literate.core.store_api.Store.read_decisions_since`)."""
    with _BLIND_LOCK:
        cursor, found = _BLIND.get(store, (0, {}))
        cursor, new = store.read_decisions_since(cursor)
        for d in new:
            if _blind_screen(d, d.stage):
                found.setdefault(d.stage, {}).setdefault(d.paper_id, []).append(d)
        _BLIND[store] = (cursor, found)
        # a copy: the cache is changed only here, under the lock
        return {paper: list(ds) for paper, ds in found.get(stage, {}).items()}


def blind_decisions(store: Store, stage: str = FILTER) -> dict[str, Decision]:
    """Each paper's newest blind screening decision by a person at ``stage`` (adopted protocol
    versions), by paper id."""
    versions = screening_versions(store)
    found: dict[str, Decision] = {}
    for d in store.read("decisions"):
        if _blind_screen(d, stage) and d.protocol_version in versions:
            found[d.paper_id] = d
    return found


def adjudications(store: Store, stage: str = FILTER) -> dict[str, Decision]:
    """Each paper's newest adjudication at ``stage`` (adopted protocol versions)."""
    versions = screening_versions(store)
    return {
        d.paper_id: d
        for d in store.read("decisions")
        if d.stage == stage and d.role == "adjudicate" and d.protocol_version in versions
    }


def record_screens(store: Store, decisions: list[Decision]) -> list[Decision]:
    """Append people's screening ``decisions`` in order, with ``blind`` set by the server.

    Only a two-reviewer review marks decisions blind, so a scoping or rapid review records them as
    before. A decision is blind when the agent's verdict on that paper and checkpoint, under the
    criteria in force, was never shown: no reveal is logged and no current verdict shows now (it
    is hidden, or there is none, for instance after a send-back voided it unseen). A blind
    decision on a paper with a current agent verdict reveals it: a ``screening.revealed`` event
    (with the protocol version) follows the decision. The log is read once per checkpoint, not
    once per decision.
    """
    dual = is_dual(store)
    state: dict[str, tuple[dict[str, Decision], dict[str, datetime], set[str]]] = {}
    written = []
    for decision in decisions:
        stage, paper = decision.stage, decision.paper_id
        if stage not in state:
            state[stage] = (
                latest_agent_decisions(store, stage),
                reveals(store, stage),
                hidden_verdicts(store, stage),
            )
        current, shown, hidden = state[stage]
        visible = paper in current and paper not in hidden  # the verdict shows now
        blind = dual and decision.role == "screen" and paper not in shown and not visible
        record = decision.model_copy(update={"blind": blind})
        store.append("decisions", record)
        written.append(record)
        hidden.discard(paper)  # a person has decided it: the verdict shows from now on
        if blind and paper in current:
            store.append(
                "events",
                Event(
                    kind=REVEALED,
                    stage=stage,
                    by=decision.by,
                    data={"paper_id": paper, "protocol_version": decision.protocol_version},
                ),
            )
            shown[paper] = record.time
    return written


def record_verdict(store: Store, decision: Decision) -> None:
    """Append the screening agent's ``decision``, and in a two-reviewer review log its showing.

    A verdict written on a paper the person has already decided blind is visible to them at once
    (a paper the agent had not reached, or the re-run after a send-back voided a verdict unseen).
    That first showing is a ``screening.revealed`` event like any other, by the agent, so every
    first showing of a verdict is on record (#415). Nothing is logged when a reveal under the
    criteria in force exists, or when no person has decided the paper blind.
    """
    store.append("decisions", decision)
    if not is_dual(store):
        return
    stage, paper = decision.stage, decision.paper_id
    # The common case first and cheaply: the agent screens a paper no person has decided yet.
    # The blind screens are kept per store and brought up to date with the decisions appended
    # since the last verdict (#847), so a run reads each decision once, not once per verdict; the
    # protocol versions and the events are read only when this paper has one (#822).
    blind = _blind_screens(store, stage).get(paper, [])
    if not blind:
        return
    versions = screening_versions(store)
    if not any(d.protocol_version in versions for d in blind) or paper in reveals(store, stage):
        return
    store.append(
        "events",
        Event(
            kind=REVEALED,
            stage=stage,
            by=decision.by,
            data={
                "paper_id": paper,
                "protocol_version": decision.protocol_version,
                "after_blind_decision": True,
            },
        ),
    )


class Disagreement(BaseModel):
    """A paper on which the person's blind decision and the agent's differ."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    person: DecisionValue
    """The person's blind decision."""
    agent: DecisionValue
    """The agent's decision before the reveal."""
    adjudication: DecisionValue | None = None
    adjudicated_by: str | None = None
    person_criterion: str = ""
    person_reason: str = ""
    """The criterion ids and reason of the person's blind decision."""
    agent_criterion: str = ""
    agent_reason: str = ""
    """The criterion ids and reason of the agent's decision before the reveal."""
    adjudication_reason: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def settled(self) -> bool:
        """Whether an adjudication settles it."""
        return self.adjudication is not None


class PhaseReport(BaseModel):
    """Independent screening at one screening checkpoint."""

    model_config = ConfigDict(frozen=True)

    stage: str
    candidates: int
    """Papers screened at this checkpoint (at full text: sought and not marked not retrieved)."""
    without_blind: tuple[str, ...]
    """Candidates with no blind decision by a person."""
    pairs: int
    """Candidates with both a blind decision and an agent decision before the reveal."""
    agreement: float | None
    kappa: float | None
    """Cohen's kappa over include / exclude / unsure; ``None`` when undefined."""
    prevalence: float | None
    """The share of compared papers the person included."""
    final_includes: int
    """Final includes a person made or checked that the agent also screened."""
    recall: float | None
    """The share of those the agent did not exclude before the reveal."""
    disagreements: tuple[Disagreement, ...]
    unsettled: int


def candidates(store: Store, stage: str = FILTER) -> list[str]:
    """The papers screened at ``stage``: the library at ``filter``; at ``filter.fulltext``, the
    full-text candidates less those marked not retrieved."""
    if stage == FULLTEXT:
        gone = not_retrieved(store)
        return [p for p in fulltext_candidates(store) if p not in gone]
    if stage not in SCREENING_AGENTS:
        raise ValueError(f"{stage!r} is not a screening checkpoint")
    return store.list_papers()


def phase_report(store: Store, stage: str = FILTER) -> PhaseReport:
    """Disagreements, percent agreement, Cohen's kappa, the prevalence of includes and the agent's
    recall on the final includes at ``stage``, from the agent's decisions before the reveal.

    Recall counts the final includes a person made or checked (an unchecked agent include would
    count itself), as the methods section does (:mod:`literate.export.methods`).
    """
    papers = candidates(store, stage)
    blind = blind_decisions(store, stage)
    agent = agent_before_reveal(store, stage)
    settled = adjudications(store, stage)
    both = [p for p in papers if p in blind and p in agent]
    pairs = [(agent[p].decision, blind[p].decision) for p in both]
    disagreements = tuple(
        Disagreement(
            paper_id=p,
            person=blind[p].decision,
            agent=agent[p].decision,
            adjudication=settled[p].decision if p in settled else None,
            adjudicated_by=settled[p].by if p in settled else None,
            person_criterion=blind[p].criterion,
            person_reason=blind[p].reason,
            agent_criterion=agent[p].criterion,
            agent_reason=agent[p].reason,
            adjudication_reason=settled[p].reason if p in settled else None,
        )
        for p in both
        if agent[p].decision != blind[p].decision
    )
    final = final_decisions(store, stage)
    includes = [
        p
        for p in papers
        if p in final
        and p in agent
        and final[p].source == "person"
        and final[p].decision.decision == "include"
    ]
    kept = sum(1 for p in includes if agent[p].decision != "exclude")
    return PhaseReport(
        stage=stage,
        candidates=len(papers),
        without_blind=tuple(p for p in papers if p not in blind),
        pairs=len(pairs),
        agreement=agreement(pairs),
        kappa=cohen_kappa(pairs),
        prevalence=(sum(h == "include" for _, h in pairs) / len(pairs)) if pairs else None,
        final_includes=len(includes),
        recall=(kept / len(includes)) if includes else None,
        disagreements=disagreements,
        unsettled=sum(1 for d in disagreements if not d.settled),
    )


def adjudicate(
    store: Store,
    stage: str,
    paper_id: str,
    decision: str,
    criterion: str,
    reason: str,
    by: str,
    note: str | None = None,
) -> Decision:
    """Record a person's adjudication of a disagreement on ``paper_id`` at ``stage``.

    The adjudicator may be the person who screened or a second named person; ``by`` is recorded.
    A later adjudication replaces an earlier one. At ``filter.fulltext`` an exclusion names
    exactly one reason, as any full-text exclusion does.

    Raises:
        DecisionError: ``by`` is not a person, the paper has no disagreement at ``stage``, or the
            decision fails :func:`~literate.core.decisions.human_decision`'s checks.
        TransitionError: the project is not at ``stage`` or has no adopted protocol. Nothing is
            written.
    """
    require_person(by)
    current = StageMachine(store).current_checkpoint
    if current != stage:
        raise TransitionError(
            f"adjudications at {stage} are recorded there; the project is at {current}"
        )
    version = store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    open_ = {d.paper_id for d in phase_report(store, stage).disagreements}
    if paper_id not in open_:
        raise DecisionError(f"{paper_id} has no disagreement to adjudicate at {stage}")
    protocol = protocol_from_yaml(store.read_version("protocol", version))
    if stage == FULLTEXT and decision == "exclude":
        ids = [i.strip() for i in criterion.split(",")]
        known = [c.id for c in (*protocol.inclusion, *protocol.exclusion)]
        if len(ids) != 1 or ids[0] not in [*known, OTHER]:
            raise DecisionError(
                "a full-text exclusion names exactly one reason: one protocol criterion id or "
                f"{OTHER!r} with the reason in words"
            )
    record = human_decision(
        store, protocol, paper_id, decision, criterion, reason, by, note=note, stage=stage
    ).model_copy(update={"role": "adjudicate"})
    store.append("decisions", record)
    return record


def refuse_confirmation(store: Store) -> None:
    """Refuse a one-click confirmation of the agent's decision in a two-reviewer review: the
    person decides blind (C6).

    Raises:
        DecisionError: the review type screens with two reviewers.
    """
    if is_dual(store):
        raise DecisionError(
            f"a {store.meta.review_type} review screens blind: decide each paper yourself; "
            "confirming the agent's decision is not available"
        )


def _settled_by_link(store: Store, stage: str) -> set[str]:
    """At full text, the reports of a linked study that has a report a person included: the
    person's link settles them, as :func:`~literate.core.fulltext.every_report_settled` says."""
    if stage != FULLTEXT:
        return set()
    human = latest_human_decisions(store, stage)
    included = {p for p, d in human.items() if d.decision == "include"}
    linked = [s for s in studies(store).values() if len(s.report_ids) > 1]
    return {r for s in linked if included & set(s.report_ids) for r in s.report_ids}


def dual_ready(store: Store, stage: str) -> str | None:
    """Why ``stage`` cannot be approved in a two-reviewer review, or ``None``: a candidate has no
    blind decision (bar a report settled by its study's link), or a disagreement is unsettled."""
    if not is_dual(store):
        return None
    report = phase_report(store, stage)
    problems = []
    missing = [p for p in report.without_blind if p not in _settled_by_link(store, stage)]
    if missing:
        shown = ", ".join(missing[:5]) + (", …" if len(missing) > 5 else "")
        problems.append(f"{len(missing)} papers have no blind decision ({shown})")
    if report.unsettled:
        open_ = [d.paper_id for d in report.disagreements if not d.settled]
        shown = ", ".join(open_[:5]) + (", …" if len(open_) > 5 else "")
        problems.append(f"{report.unsettled} disagreements are unsettled ({shown})")
    if not problems:
        return None
    return f"{stage} cannot be approved: " + "; ".join(problems)


@approval_check(FILTER)
def filter_dual_ready(store: Store, by: str) -> str | None:
    """Two-reviewer review: every paper decided blind and every disagreement adjudicated."""
    return dual_ready(store, FILTER)


@approval_check(FULLTEXT)
def fulltext_dual_ready(store: Store, by: str) -> str | None:
    """Two-reviewer review: every sought report decided blind and every disagreement settled."""
    return dual_ready(store, FULLTEXT)
