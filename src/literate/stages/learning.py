"""Start the next active learning round at ``filter`` (H3-5a, SPEC §7).

Once the person has labelled every paper chosen so far, :func:`start_next_round` has the filter
agent try a seeded pool of up to :data:`~literate.core.learning.POOL_SIZE` unlabelled papers with
the guide in force, as a trial (no screening decision is recorded, and the person never sees these
verdicts before labelling), and chooses the :data:`~literate.core.learning.ROUND_SIZE` it was least
sure of for the person to label next. The round is one ``learning.round`` event.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from literate.core.calibration import calibration_sample, seeded_order
from literate.core.decisions import latest_human_decisions
from literate.core.flow import ProjectFlow
from literate.core.guide import adopted_guide
from literate.core.learning import (
    LEARNING_ROUND,
    POOL_SIZE,
    ROUND_SIZE,
    PoolVerdict,
    RoundDisagreement,
    failed_checks,
    learning_needs,
    learning_rounds,
    learning_target,
    least_sure,
    round_disagreements,
    round_one,
)
from literate.core.machine import TransitionError
from literate.core.models import Event
from literate.core.protocol import Protocol, protocol_from_yaml
from literate.core.screening import criterion_ids
from literate.core.versions import screening_base
from literate.runtime.base import AgentRuntime
from literate.runtime.cost import CostTracker
from literate.stages.criteria_trial import trial_screen

CHECKPOINT = "filter"
AGENT_ID = "filter-agent"


class RoundSummary(BaseModel):
    """One round as the person may see it: no pool verdict, which would unblind their labels."""

    model_config = ConfigDict(frozen=True)

    round: int
    guide_version: int | None
    tried: int
    picked: tuple[str, ...]
    time: str | None


class RoundsView(BaseModel):
    """Where the learning rounds stand: what the API and the web UI show (H3-5b)."""

    model_config = ConfigDict(frozen=True)

    rounds: tuple[RoundSummary, ...]
    sample: tuple[str, ...]
    """The calibration sample so far (round 1 and the papers chosen; before any round, round 1)."""
    labelled: tuple[str, ...]
    """The sample papers a person has labelled."""
    size: int
    """The review type's calibration size, which the rounds fill."""
    can_start: bool
    classic: bool
    """No round exists and the seeded sample was labelled in full: rounds are not in use."""
    why_not: str | None
    """Why the next round cannot start now, when it cannot."""
    waiting: str | None
    """What screening waits for (``learning_needs``), or ``None``."""
    disagreements: tuple[RoundDisagreement, ...]


def rounds_view(flow: ProjectFlow) -> RoundsView:
    """The rounds, the sample, whether the next can start and the disagreements, never a pool
    verdict on a paper the person has not labelled (rule 5)."""
    store = flow.store
    rounds = learning_rounds(store)
    labelled = latest_human_decisions(store)
    sample = calibration_sample(store)
    classic = not rounds and bool(sample) and all(p in labelled for p in sample)
    if not rounds:
        sample = round_one(sample, labelled, store.settings.calibration_size)
    try:
        check_round(flow)
        why_not: str | None = None
    except TransitionError as exc:
        why_not = str(exc)
    return RoundsView(
        rounds=tuple(
            RoundSummary(
                round=r.round,
                guide_version=r.guide_version,
                tried=len(r.pool),
                picked=r.picked,
                time=r.time.isoformat() if r.time else None,
            )
            for r in rounds
        ),
        sample=tuple(sample),
        labelled=tuple(p for p in sample if p in labelled),
        size=learning_target(store),
        can_start=why_not is None,
        classic=classic,
        why_not=why_not,
        waiting=learning_needs(store, calibration_sample(store)) if rounds else None,
        disagreements=tuple(round_disagreements(store)),
    )


class RoundOutcome(BaseModel):
    """What starting a round produced."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    round: int | None = None
    picked: tuple[str, ...] = ()
    tried: int = 0
    stopped: str | None = None
    reason: str | None = None
    cost_usd: float = 0.0


def check_round(flow: ProjectFlow) -> tuple[int, Protocol, list[str], list[str]]:
    """The protocol version, protocol, the papers chosen so far (round 1 before any round) and the
    pool candidates of the next round.

    Raises:
        TransitionError: the project is not at ``filter`` or ``filter`` awaits review or is
            approved; there is no adopted protocol or it has no criteria; a paper chosen so far
            has no person's decision; the sample is already full, or was labelled in full before any
            round (the classic calibration); or no unlabelled paper is left.
            Nothing is written.
    """
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"learning rounds run at {CHECKPOINT}; the project is at {machine.current_checkpoint}"
        )
    if machine.status in ("awaiting_review", "approved"):
        raise TransitionError(f"cannot start a learning round: filter is {machine.status}")
    store = flow.store
    version = store.meta.protocol_version
    if version < 1:
        raise TransitionError("the project has no adopted protocol; approve scoping first")
    protocol = protocol_from_yaml(store.read_version("protocol", version))
    if not criterion_ids(protocol):
        raise TransitionError(f"protocol v{version} has no inclusion or exclusion criteria")
    sample = calibration_sample(store)
    labelled = latest_human_decisions(store)
    if not learning_rounds(store):  # before round 2, the papers chosen so far are round 1
        if sample and all(p in labelled for p in sample) and not failed_checks(store):
            raise TransitionError(
                f"the {len(sample)} calibration papers are already labelled; screen the library "
                "next (rounds choose the calibration papers, so they come before it is labelled)"
            )
        sample = round_one(sample, labelled, store.settings.calibration_size)
    waiting = [p for p in sample if p not in labelled]
    if waiting:
        raise TransitionError(
            f"label the {len(waiting)} chosen papers first ({', '.join(waiting[:5])}); the next "
            "round learns from your labels"
        )
    library = store.list_papers()
    if len(sample) >= min(learning_target(store), len(library)):
        raise TransitionError(
            f"the learning sample is full ({len(sample)} papers); screen the library next"
        )
    chosen = set(sample)
    candidates = [p for p in library if p not in chosen and p not in labelled]
    if not candidates:
        raise TransitionError("every paper is labelled or chosen; there is nothing left to try")
    return version, protocol, sample, candidates


def start_next_round(
    flow: ProjectFlow,
    runtime: AgentRuntime,
    tracker: CostTracker,
    *,
    model: str | None = None,
    seed: int | None = None,
) -> RoundOutcome:
    """Try a pool with the guide in force and choose the least sure papers for the next round.

    A budget stop during the pool chooses from the papers tried so far; with none tried nothing
    is written and the outcome says why.

    Raises:
        TransitionError: as :func:`check_round`.
    """
    version, protocol, sample, candidates = check_round(flow)
    store = flow.store
    number = len(learning_rounds(store)) + 2  # round 1 is the seeded start
    order = f"{store.slug}:pool-v{screening_base(store)}-r{number}"
    pool_ids = seeded_order(order, candidates)[:POOL_SIZE]
    guide = adopted_guide(store)
    pool: list[PoolVerdict] = []
    stopped: str | None = None
    cost = 0.0
    for paper_id in pool_ids:
        row, spent = trial_screen(
            store,
            protocol,
            paper_id,
            runtime,
            tracker,
            checkpoint=CHECKPOINT,
            guide=guide,
            model=model,
            seed=seed,
        )
        cost += spent
        if row is None:
            stopped = "budget"
            break
        if row.failure == "error":  # the runtime, not the paper: least sure would be a guess
            return RoundOutcome(
                ok=False,
                stopped="error",
                reason=f"the round stopped: {row.reason}",
                cost_usd=cost,
            )
        pool.append(
            PoolVerdict(
                paper_id=paper_id,
                decision=row.decision,
                criterion=row.criterion,
                confidence=row.confidence,
            )
        )
    if not pool:
        return RoundOutcome(
            ok=False,
            stopped=stopped,
            reason=f"{stopped or 'budget'}: no paper of the pool could be tried",
            cost_usd=cost,
        )
    room = learning_target(store) - len(sample)
    picked = least_sure(pool, min(ROUND_SIZE, room))
    store.append(
        "events",
        Event(
            kind=LEARNING_ROUND,
            stage=CHECKPOINT,
            by=AGENT_ID,
            data={
                **({"round_one": sample} if number == 2 else {}),
                "round": number,
                "protocol_version": version,
                "guide_version": guide.version if guide else None,
                "pool": [v.model_dump(mode="json") for v in pool],
                "picked": picked,
                "stopped": stopped,
            },
        ),
    )
    return RoundOutcome(
        ok=True,
        round=number,
        picked=tuple(picked),
        tried=len(pool),
        stopped=stopped,
        cost_usd=cost,
    )
