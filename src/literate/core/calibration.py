"""Calibration of the filter agent against people's decisions (SPEC §3.8 Calibration, rule 5).

:func:`calibration_sample` draws the papers a person labels first: ``calibration_size`` library
papers in an order seeded per paper by the project slug and protocol version, so the same
project gives the same sample everywhere. :func:`calibration_report` pairs each sample paper's
current agent decision with its latest human decision and reports agreement (the share of papers on
which they agree) and Cohen's kappa. :func:`checks_due` lists the agent decisions the review type's
bundle says a person must check and nobody has yet. Everything is computed from the log;
:func:`record_calibration` only notes a complete result as a ``calibration.done`` event.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.decisions import (
    FILTER,
    FILTER_AGENT,
    UNSCREENED,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.learning import rounds_sample
from literate.core.models import DecisionValue, Event
from literate.core.store import ProjectStore
from literate.core.versions import screening_base, screening_versions


class Disagreement(BaseModel):
    """A sample paper on which the agent and the person decided differently."""

    model_config = ConfigDict(frozen=True)

    paper_id: str
    agent: DecisionValue
    human: DecisionValue


class CalibrationReport(BaseModel):
    """Agreement between the agent and the people on the calibration sample."""

    model_config = ConfigDict(frozen=True)

    sample: tuple[str, ...]
    """The calibration sample, in draw order."""
    labelled: tuple[str, ...]
    """Sample papers with a person's decision."""
    screened: tuple[str, ...]
    """Sample papers with a current agent decision."""
    n: int
    """Sample papers with both, the ones agreement is measured on."""
    agreement: float | None
    """Share of the ``n`` papers on which agent and person agree; ``None`` when ``n`` is 0."""
    kappa: float | None
    """Cohen's kappa over the ``n`` papers; ``None`` when undefined (see :func:`cohen_kappa`)."""
    disagreements: tuple[Disagreement, ...] = ()

    @property
    def complete(self) -> bool:
        """Every sample paper has both a person's and the agent's decision."""
        return bool(self.sample) and self.n == len(self.sample)


def calibration_sample(store: ProjectStore) -> list[str]:
    """The first ``calibration_size`` library papers in a seeded order (all, if fewer).

    Each paper's place is ``sha256(<slug>:protocol-v<N>:<paper id>)``, so it does not depend on
    the other papers: adding a paper changes at most one place in the sample. Once a learning
    round has started (H3-5), the sample is round 1 (the first papers of this order) and the
    papers the rounds chose (:func:`~literate.core.learning.rounds_sample`).
    """
    if calibration_skipped(store) is not None:
        return []  # a person chose to let the agent screen without a calibration
    seed = f"{store.slug}:protocol-v{screening_base(store)}"
    papers = sorted(store.list_papers(), key=lambda p: _rank(seed, p))
    chosen = rounds_sample(store, papers)  # active learning rounds (H3-5), once one has started
    return chosen if chosen is not None else papers[: store.settings.calibration_size]


def _rank(seed: str, paper_id: str) -> str:
    return hashlib.sha256(f"{seed}:{paper_id}".encode()).hexdigest()


def seeded_order(seed: str, papers: Sequence[str]) -> list[str]:
    """``papers`` in the order ``sha256(<seed>:<paper id>)`` gives: reproducible, and each paper's
    place does not depend on the others."""
    return sorted(papers, key=lambda p: _rank(seed, p))


def agreement(pairs: Sequence[tuple[str, str]]) -> float | None:
    """The share of ``(agent, human)`` pairs that agree; ``None`` for no pairs."""
    if not pairs:
        return None
    return sum(a == h for a, h in pairs) / len(pairs)


def cohen_kappa(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Cohen's kappa of ``(agent, human)`` pairs: ``(po - pe) / (1 - pe)``.

    ``po`` is the observed agreement and ``pe`` the agreement expected by chance from each side's
    marginal shares. ``None`` for no pairs, or when ``pe`` is 1 (both sides always gave the same
    single value), where kappa is undefined.
    """
    if not pairs:
        return None
    n = len(pairs)
    po = sum(a == h for a, h in pairs) / n
    agent = Counter(a for a, _ in pairs)
    human = Counter(h for _, h in pairs)
    pe = sum(agent[k] * human[k] for k in agent.keys() | human.keys()) / (n * n)
    if pe >= 1.0:
        return None
    return (po - pe) / (1.0 - pe)


def calibration_report(store: ProjectStore) -> CalibrationReport:
    """Agreement and kappa between the current agent and human decisions on the sample."""
    sample = calibration_sample(store)
    agent = latest_agent_decisions(store)
    human = latest_human_decisions(store)
    both = [p for p in sample if p in agent and p in human]
    pairs = [(agent[p].decision, human[p].decision) for p in both]
    return CalibrationReport(
        sample=tuple(sample),
        labelled=tuple(p for p in sample if p in human),
        screened=tuple(p for p in sample if p in agent),
        n=len(both),
        agreement=agreement(pairs),
        kappa=cohen_kappa(pairs),
        disagreements=tuple(
            Disagreement(paper_id=p, agent=agent[p].decision, human=human[p].decision)
            for p in both
            if agent[p].decision != human[p].decision
        ),
    )


CALIBRATION_SKIPPED = "calibration.skipped"
"""A person chose to let the filter agent screen without a calibration (``skipped`` true), or
took that back (``skipped`` false): the latest event for the current criteria counts."""


def calibration_skipped(store: ProjectStore) -> Event | None:
    """The event in force if a person skipped the filter calibration, else ``None``.

    The owner's request of 2026-12-14: a person who trusts the agent can let it screen straight
    away. The choice holds for the current criteria (:func:`screening_versions`): a protocol that
    changes them needs a new choice. Human checks after screening (the bundle's) still apply.
    """
    versions = screening_versions(store)
    latest = None
    for event in store.read("events"):
        if event.kind == CALIBRATION_SKIPPED and event.data.get("protocol_version") in versions:
            latest = event
    return latest if latest is not None and latest.data.get("skipped") else None


CALIBRATION_DONE = "calibration.done"
"""The event a complete calibration leaves: protocol version, sample, ``n``, agreement, kappa."""


def since_send_back(store: ProjectStore) -> datetime | None:
    """When ``filter`` was last sent back, which voids the agent's screening before it."""
    sent_back = [
        e.time for e in store.read("events") if e.kind == "stage.send_back" and e.stage == FILTER
    ]
    return sent_back[-1] if sent_back else None


def record_calibration(store: ProjectStore) -> CalibrationReport | None:
    """Append ``calibration.done`` if the calibration is complete and not yet recorded.

    Recorded once per protocol version and send-back of ``filter``.

    Returns:
        The report if it is complete (recorded now or before), else ``None``.
    """
    report = calibration_report(store)
    if not report.complete:
        return None
    version = store.meta.protocol_version
    versions = screening_versions(store)
    since = since_send_back(store)
    for event in store.read("events"):
        if (
            event.kind == CALIBRATION_DONE
            and event.data.get("protocol_version") in versions
            and (since is None or event.time > since)
        ):
            return report
    store.append(
        "events",
        Event(
            kind=CALIBRATION_DONE,
            stage=FILTER,
            by=FILTER_AGENT,
            data={
                "protocol_version": version,
                "sample": list(report.sample),
                "n": report.n,
                "agreement": report.agreement,
                "kappa": report.kappa,
                "disagreements": len(report.disagreements),
            },
        ),
    )
    return report


def spot_check_sample(store: ProjectStore, papers: Sequence[str], fraction: float) -> list[str]:
    """``ceil(fraction * len(papers))`` of ``papers`` in a shuffle seeded by slug and protocol."""
    seed = f"{store.slug}:spot-check-v{screening_base(store)}"
    ordered = sorted(papers, key=lambda p: _rank(seed, p))
    return ordered[: math.ceil(fraction * len(ordered))]


def checks_due(store: ProjectStore) -> list[str]:
    """Papers whose current agent decision needs a person's check and has none, library order.

    The bundle decides (SPEC §3.3): ``all`` checks every decision; ``unsure_and_includes``
    checks includes and unsures; ``spot_check:<f>`` checks a seeded sample of that fraction
    (:func:`spot_check_sample`). An agent exclude is always checked when the bundle's
    ``agent_may_exclude_alone`` is false. A paper the agent could not screen (criterion
    :data:`~literate.core.decisions.UNSCREENED`) is always checked (H7-1). Any person's decision
    for the paper counts as a check.
    """
    settings = store.settings
    checks = settings.checks
    agent = latest_agent_decisions(store)
    human = latest_human_decisions(store)
    due = {
        paper
        for paper, decision in agent.items()
        if checks.applies_to(decision.decision)
        or (decision.decision == "exclude" and not settings.agent_may_exclude_alone)
        or decision.criterion == UNSCREENED
    }
    if checks.mode == "spot_check" and checks.fraction is not None:
        due.update(spot_check_sample(store, list(agent), checks.fraction))
    return [p for p in store.list_papers() if p in due and p not in human]
