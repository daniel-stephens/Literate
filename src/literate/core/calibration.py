"""Calibration of the filter agent against people's decisions (SPEC §3.8 Calibration, rule 5).

:func:`calibration_sample` draws the papers a person labels first: ``calibration_size`` library
papers in an order shuffled with a seed from the project slug and protocol version, so the same
project gives the same sample everywhere. :func:`calibration_report` pairs each sample paper's
current agent decision with its latest human decision and reports agreement (the share of papers on
which they agree) and Cohen's kappa. Everything is computed from the log; nothing is stored here.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from literate.core.decisions import latest_agent_decisions, latest_human_decisions
from literate.core.models import DecisionValue
from literate.core.store import ProjectStore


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
    """The first ``calibration_size`` library papers in a seeded shuffle (all, if fewer)."""
    papers = sorted(store.list_papers())
    seed = f"{store.slug}:protocol-v{store.meta.protocol_version}"
    random.Random(seed).shuffle(papers)
    return papers[: store.settings.calibration_size]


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
