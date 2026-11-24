"""Active learning rounds: the calibration papers chosen where the agent is least sure (H3-5).

Without rounds the calibration sample is ``calibration_size`` papers in a seeded order
(:func:`~literate.core.calibration.calibration_sample`). With rounds, round 1 is the first
:data:`ROUND_SIZE` papers of that order; each later round is a ``learning.round`` event, written
when the filter agent has tried a pool of unlabelled papers with the guide in force and the least
sure ones were chosen for the person to label next (:func:`least_sure`). The sample is then round 1
plus every paper chosen since, up to ``calibration_size``. Everything is read from the log; this
module never calls an agent (that is :mod:`literate.stages.learning`).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.decisions import latest_human_decisions
from literate.core.models import DecisionValue
from literate.core.store import ProjectStore
from literate.core.versions import screening_versions

ROUND_SIZE = 5
"""Papers a person labels in one round."""
POOL_SIZE = 40
"""Unlabelled papers the agent tries in a round before the least sure are chosen."""
HOLDOUT_DONE = "holdout.done"
"""A blind check's result (H3-6): papers, agreement, kappa, whether it passed, the sample size."""
HOLDOUT_ACCEPTED = "holdout.accepted"
"""A person went ahead after a failed check, with a reason (H3-6)."""
LEARNING_ROUND = "learning.round"
"""The event a round leaves: its number, the guide, the pool's verdicts, the papers chosen."""


class PoolVerdict(BaseModel):
    """What the agent would decide on one pool paper; ``decision`` ``None`` when not judged."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    decision: DecisionValue | None = None
    criterion: str | None = None
    confidence: float | None = None


class LearningRound(BaseModel):
    """One round after the first: the pool the agent tried and the papers chosen from it."""

    model_config = ConfigDict(frozen=True)

    round_one: tuple[str, ...] | None = None
    """On round 2 only: round 1 as it stood (the first papers and any already labelled)."""
    round: int
    protocol_version: int
    guide_version: int | None = None
    pool: tuple[PoolVerdict, ...] = ()
    picked: tuple[str, ...] = ()
    stopped: str | None = None
    time: datetime | None = None


class RoundDisagreement(BaseModel):
    """A chosen paper whose person's label differs from what the agent said in the pool."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    round: int
    guide_version: int | None = None
    """The guide the agent read in that round (``None``: no guide)."""
    agent: DecisionValue | None
    """``None`` when the agent could not judge the paper."""
    human: DecisionValue
    reason: str


def learning_rounds(store: ProjectStore) -> list[LearningRound]:
    """The rounds under a protocol version with the current criteria, oldest first."""
    versions = screening_versions(store)
    rounds = []
    for event in store.read("events"):
        if event.kind != LEARNING_ROUND or event.data.get("protocol_version") not in versions:
            continue
        rounds.append(LearningRound.model_validate({**event.data, "time": event.time}))
    return rounds


def failed_checks(store: ProjectStore) -> int:
    """Blind checks under the current criteria that fell below the threshold (H3-6)."""
    versions = screening_versions(store)
    return sum(
        1
        for e in store.read("events")
        if e.kind == HOLDOUT_DONE
        and e.data.get("protocol_version") in versions
        and e.data.get("passed") is False
    )


def learning_target(store: ProjectStore) -> int:
    """How many calibration papers the rounds fill: ``calibration_size``, and one more round of
    :data:`ROUND_SIZE` for each failed blind check (H3-6)."""
    return store.settings.calibration_size + ROUND_SIZE * failed_checks(store)


def check_settled(store: ProjectStore) -> bool:
    """The latest blind check passed, or a person went ahead after it (H3-6)."""
    versions = screening_versions(store)
    latest = None
    for event in store.read("events"):
        check = event.kind == HOLDOUT_DONE and event.data.get("protocol_version") in versions
        went_ahead = event.kind == HOLDOUT_ACCEPTED and latest is not None
        if check or went_ahead:
            latest = event
    if latest is None:
        return False
    return latest.kind == HOLDOUT_ACCEPTED or latest.data.get("passed") is True


def round_one(seeded_sample: Sequence[str], labelled: Collection[str], size: int) -> list[str]:
    """Round 1: the first :data:`ROUND_SIZE` papers of the seeded sample, and any other paper of
    it a person had already labelled, so labels given the classic way still count."""
    first = set(seeded_sample[: min(ROUND_SIZE, size)])
    return [p for p in seeded_sample if p in first or p in labelled][:size]


def rounds_sample(store: ProjectStore, seeded: Sequence[str]) -> list[str] | None:
    """The sample once rounds exist: round 1 (as round 2 recorded it, else the first
    :data:`ROUND_SIZE` of ``seeded``) and the papers chosen since, in order, still in the library,
    up to ``calibration_size``; ``None`` while no round has started (the seeded sample holds)."""
    rounds = learning_rounds(store)
    if not rounds:
        return None
    size = store.settings.calibration_size
    library = set(store.list_papers())
    start = rounds[0].round_one
    target = learning_target(store)
    chosen = [p for p in start if p in library] if start else list(seeded[: min(ROUND_SIZE, size)])
    for item in rounds:
        chosen.extend(p for p in item.picked if p in library)
    return list(dict.fromkeys(chosen))[:target]


def least_sure(pool: Sequence[PoolVerdict], n: int) -> list[str]:
    """The ``n`` pool papers the agent is least sure of: not judged, then ``unsure``, then the
    lowest confidence; ties keep the pool's (seeded) order."""

    def rank(item: tuple[int, PoolVerdict]) -> tuple[int, float, int]:
        index, verdict = item
        if verdict.decision is None:
            return (0, 0.0, index)
        kind = 1 if verdict.decision == "unsure" else 2
        return (kind, verdict.confidence if verdict.confidence is not None else 0.0, index)

    return [v.paper_id for _, v in sorted(enumerate(pool), key=rank)[: max(0, n)]]


def learning_needs(store: ProjectStore, sample: Sequence[str]) -> str | None:
    """Why screening must wait for another round, or ``None``: rounds are under way and the
    sample is short of ``calibration_size`` while the library has more papers."""
    if not learning_rounds(store) or check_settled(store):
        return None
    chosen = set(sample)
    labelled = latest_human_decisions(store)
    left = [p for p in store.list_papers() if p not in chosen and p not in labelled]
    target = min(learning_target(store), len(sample) + len(left))
    if len(sample) >= target:  # full, or no paper is left for a round to choose
        return None
    return (
        f"learning rounds: {len(sample)} of {target} calibration papers chosen; label them and "
        "start the next round"
    )


def round_disagreements(store: ProjectStore) -> list[RoundDisagreement]:
    """Chosen papers whose person's current label differs from the agent's pool verdict, in round
    order: what the guide got wrong, for the guide agent to learn from (H3-5)."""
    human = latest_human_decisions(store)
    found = []
    for item in learning_rounds(store):
        verdicts = {v.paper_id: v for v in item.pool}
        for paper in item.picked:
            label = human.get(paper)
            verdict = verdicts.get(paper)
            if label is None or verdict is None or verdict.decision == label.decision:
                continue
            found.append(
                RoundDisagreement(
                    paper_id=paper,
                    round=item.round,
                    guide_version=item.guide_version,
                    agent=verdict.decision,
                    human=label.decision,
                    reason=label.reason,
                )
            )
    return found
