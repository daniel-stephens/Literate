"""A measured miss rate for title-and-abstract screening (SPEC §7, H13-9).

The agent excludes most papers without a person looking at them. How many of those should have
been kept is not known from the decisions people made anyway, so it is measured: a person starts a
check (:func:`start_check`), which draws a seeded random sample of the papers the agent excluded
and no person has decided, and records it in a ``miss_rate.started`` event. The person then
screens the sampled papers with ordinary decisions. :func:`miss_rate` reads the result from the
log: a sampled paper the person did not exclude (``include`` or ``unsure``) is a *miss*.

From ``m`` misses among ``n`` checked papers, the estimated share missed is ``m / n`` with a 95%
Wilson score interval (:func:`wilson`), and the estimated recall of the screening is
``I / (I + p * U)``: ``I`` the papers finally included at this stage (found misses among them)
and ``U`` the agent's excludes that still have no person's decision. The person checking sees the
agent's verdict, so this measures the agent's excludes against a person's reading; it is not a
second, blind screening.
"""

from __future__ import annotations

import math
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.calibration import seeded_order
from literate.core.decisions import (
    FILTER,
    final_decisions,
    latest_agent_decisions,
    latest_human_decisions,
    require_person,
)
from literate.core.machine import TransitionError
from literate.core.models import Event
from literate.core.store_api import Store
from literate.core.versions import screening_base

MISS_RATE_STARTED = "miss_rate.started"
"""The event of a check's start: its sample, the population it was drawn from, and the seed."""
DEFAULT_SAMPLE = 30
MAX_SAMPLE = 500
Z_95 = 1.959963984540054
"""The normal quantile of a two-sided 95% interval."""


class MissRateError(ValueError):
    """A sample size that cannot be drawn."""


class MissRate(BaseModel):
    """One miss-rate check as it stands."""

    model_config = ConfigDict(frozen=True)

    started: datetime
    by: str
    """Who started it."""
    sample: tuple[str, ...]
    population: int
    """The agent's excludes with no person's decision when the sample was drawn."""
    checked: tuple[str, ...]
    """The sampled papers a person has decided since the start, in sample order."""
    misses: tuple[str, ...]
    """The checked papers the person did not exclude."""
    checkers: tuple[str, ...]
    unchecked_excludes: int
    """The agent's excludes that have no person's decision now (``U`` in the module doc)."""
    included: int
    """Papers finally included at this stage now (``I``)."""
    rate: float | None
    """The estimated share of the agent's excludes that are misses; ``None`` until one is
    checked."""
    rate_low: float | None
    rate_high: float | None
    recall: float | None
    """The estimated recall; ``None`` until one is checked, or when nothing is included and
    nothing is estimated missed."""
    recall_low: float | None
    recall_high: float | None

    @property
    def complete(self) -> bool:
        """Every sampled paper has a person's decision."""
        return len(self.checked) == len(self.sample)

    @property
    def remaining(self) -> tuple[str, ...]:
        """The sampled papers still to check, in sample order."""
        done = set(self.checked)
        return tuple(p for p in self.sample if p not in done)


def wilson(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """The Wilson score interval for ``successes`` of ``n`` (``n`` at least 1), clipped to 0 to 1.
    It stays inside 0 to 1 and is sensible at 0 successes, which the plain interval is not."""
    p = successes / n
    centre = p + z * z / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    low = 0.0 if successes == 0 else max(0.0, (centre - spread) / scale)  # exact at the ends
    high = 1.0 if successes == n else min(1.0, (centre + spread) / scale)
    return low, high


def agent_alone_excludes(store: Store) -> list[str]:
    """The papers the agent excluded at title-and-abstract screening that no person has decided,
    in library order: the papers a miss could hide among."""
    agent = latest_agent_decisions(store, FILTER)
    human = latest_human_decisions(store, FILTER)
    return [
        p
        for p in store.list_papers()
        if p in agent and agent[p].decision == "exclude" and p not in human
    ]


def _starts(store: Store) -> list[Event]:
    return [e for e in store.read("events") if e.kind == MISS_RATE_STARTED]


def start_check(store: Store, by: str, size: int = DEFAULT_SAMPLE) -> MissRate:
    """Draw and record the sample of a new miss-rate check.

    The sample is the first ``size`` of :func:`agent_alone_excludes` in a seeded order (the slug,
    the screening's protocol version and how many checks came before), or all of them if fewer.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        MissRateError: ``size`` is not between 1 and :data:`MAX_SAMPLE`.
        TransitionError: the agent has excluded no paper on its own, or the latest check still
            has papers to decide.
    """
    require_person(by)
    if not 1 <= size <= MAX_SAMPLE:
        raise MissRateError(f"the sample size is between 1 and {MAX_SAMPLE}, not {size}")
    latest = miss_rate(store)
    if latest is not None and not latest.complete:
        raise TransitionError(
            f"the miss-rate check started by {latest.by} still has "
            f"{len(latest.remaining)} papers to decide; finish it before starting another"
        )
    population = agent_alone_excludes(store)
    if not population:
        raise TransitionError(
            "there is nothing to check: the agent has excluded no paper that a person has not "
            "decided"
        )
    seed = f"{store.slug}:miss-rate-v{screening_base(store)}:{len(_starts(store)) + 1}"
    sample = seeded_order(seed, population)[:size]
    store.append(
        "events",
        Event(
            kind=MISS_RATE_STARTED,
            stage=FILTER,
            by=by,
            data={"papers": sample, "population": len(population), "seed": seed},
        ),
    )
    found = miss_rate(store)
    assert found is not None
    return found


def miss_rate(store: Store) -> MissRate | None:
    """The latest miss-rate check and what it shows so far; ``None`` when none was started."""
    starts = _starts(store)
    if not starts:
        return None
    start = starts[-1]
    sample = tuple(str(p) for p in start.data.get("papers", []))
    human = latest_human_decisions(store, FILTER)
    checked = tuple(p for p in sample if p in human and human[p].time > start.time)
    misses = tuple(p for p in checked if human[p].decision != "exclude")
    included = sum(1 for f in final_decisions(store, FILTER).values() if _included(f.decision))
    unchecked = len(agent_alone_excludes(store))
    rate = low = high = recall = recall_low = recall_high = None
    if checked:
        n = len(checked)
        rate = len(misses) / n
        low, high = wilson(len(misses), n)
        recall, recall_low, recall_high = (
            _recall(included, share * unchecked) for share in (rate, high, low)
        )
    return MissRate(
        started=start.time,
        by=start.by or "",
        sample=sample,
        population=int(start.data.get("population", len(sample))),
        checked=checked,
        misses=misses,
        checkers=tuple(sorted({human[p].by for p in checked})),
        unchecked_excludes=unchecked,
        included=included,
        rate=rate,
        rate_low=low,
        rate_high=high,
        recall=recall,
        recall_low=recall_low,
        recall_high=recall_high,
    )


def _included(decision: object) -> bool:
    return getattr(decision, "decision", None) == "include"


def _recall(included: int, missed: float) -> float | None:
    """``included / (included + missed)``; ``None`` when both are 0 (nothing to recall)."""
    total = included + missed
    return included / total if total > 0 else None
