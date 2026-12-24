"""A measured miss rate for title-and-abstract screening (SPEC §7, H13-9).

The agent excludes most papers without a person looking at them. How many of those should have
been kept is not known from the decisions people made anyway, so it is measured: a person starts a
check (:func:`start_check`), which draws a seeded random sample of the papers the agent excluded
and no person has decided, and records it in a ``miss_rate.started`` event. The person then
screens the sampled papers with ordinary decisions. :func:`miss_rate` reads the result from the
log: a sampled paper the person did not exclude (``include`` or ``unsure``) is a *miss*.

From ``m`` misses among ``n`` checked papers, the estimated share missed is ``m / n`` with a 95%
Wilson score interval (:func:`wilson`), and the estimated recall of the screening is
``I / (I + p * U)``: ``I`` the relevant papers found at this stage (those finally included, and
the sampled papers a person marked ``unsure``) and ``U`` the agent's excludes that still have no
person's decision. The check belongs to one screening: a send-back of ``filter``, a change of
the criteria, or the agent screening again (a re-screen with a new guide) starts it afresh
(:func:`_starts`); further samples for the same screening are pooled. The person checking sees the
agent's verdict, so this measures the agent's excludes against a person's reading; it is not a
second, blind screening.
"""

from __future__ import annotations

import math
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from literate.core.calibration import seeded_order, since_send_back
from literate.core.decisions import (
    FILTER,
    FILTER_AGENT,
    latest_agent_decisions,
    latest_human_decisions,
    require_person,
)
from literate.core.dual import hidden_verdicts, is_dual, shown_final_decisions
from literate.core.holdout import pending_check
from literate.core.machine import TransitionError
from literate.core.models import Event
from literate.core.store_api import Store
from literate.core.versions import screening_base, screening_versions

MISS_RATE_STARTED = "miss_rate.started"
"""The event of a sample's draw: its papers, the population it was drawn from, the seed and the
protocol version."""
DEFAULT_SAMPLE = 30
MAX_SAMPLE = 500
Z_95 = 1.959963984540054
"""The normal quantile of a two-sided 95% interval."""


class MissRateError(ValueError):
    """A sample size that cannot be drawn."""


class MissRate(BaseModel):
    """The miss-rate check of the current screening as it stands: every sample drawn since the
    agent last screened under the current criteria, pooled."""

    model_config = ConfigDict(frozen=True)

    started: datetime
    """When the first sample was drawn."""
    by: str
    """Who started it (the first sample)."""
    draws: int
    """How many samples were drawn; a later one extends the earlier ones."""
    sample: tuple[str, ...]
    """Every sampled paper, in the order drawn."""
    population: int
    """The agent's excludes with no person's decision when the first sample was drawn; later
    samples were drawn from what the earlier ones left of it."""
    checked: tuple[str, ...]
    """The sampled papers a person has decided since their sample was drawn, in sample order."""
    misses: tuple[str, ...]
    """The checked papers the person did not exclude (``include`` or ``unsure``)."""
    checkers: tuple[str, ...]
    unchecked_excludes: int
    """The agent's excludes that have no person's decision now (``U`` in the module doc)."""
    included: int
    """Papers finally included at this stage now."""
    found_unsure: int
    """The misses a person marked ``unsure``: found, though not (yet) included. They count as
    found in the recall estimate, as an unchecked paper like them counts as missed."""
    rate: float | None
    """The estimated share of the agent's excludes that are misses; ``None`` until one is
    checked."""
    rate_low: float | None
    rate_high: float | None
    recall: float | None
    """The estimated recall; ``None`` until one is checked, or when nothing is found and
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

    def view(self) -> dict[str, object]:
        """The check as the API and the checkpoint's view send it: the fields and what is
        derived from them."""
        return {
            **self.model_dump(mode="json"),
            "complete": self.complete,
            "remaining": list(self.remaining),
        }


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
    in library order: the papers a miss could hide among. A paper whose agent verdict the person
    may not see yet (:func:`~literate.core.dual.hidden_verdicts`: a pending blind check's, or any
    undecided paper of a two-reviewer review) is left out: naming it in a sample would tell the
    person that the agent excluded it."""
    agent = latest_agent_decisions(store, FILTER)
    human = latest_human_decisions(store, FILTER)
    hidden = hidden_verdicts(store, FILTER)
    return [
        p
        for p in store.list_papers()
        if p in agent and agent[p].decision == "exclude" and p not in human and p not in hidden
    ]


def _all_starts(store: Store) -> list[Event]:
    return [e for e in store.read("events") if e.kind == MISS_RATE_STARTED]


def _starts(store: Store) -> list[Event]:
    """The samples drawn for the current screening, oldest first. A sample measures the agent's
    excludes as they stood when it was drawn, so it stops counting when the agent screens again:

    * after a send-back of ``filter`` (which voids the agent's screening), as for the blind check;
    * under other criteria (:func:`~literate.core.versions.screening_versions`);
    * once the agent has made any later title-and-abstract decision: a re-screen with a new
      guide (H3-7) replaces exactly the excludes the rate is extrapolated over, and a run that
      goes on after the draw changes the population it was drawn from.
    """
    versions = screening_versions(store)
    since = since_send_back(store)
    agent = [d.time for d in store.read("decisions") if d.stage == FILTER and d.by == FILTER_AGENT]
    last_screened = max(agent, default=None)
    return [
        e
        for e in _all_starts(store)
        if (since is None or e.time > since)
        and e.data.get("protocol_version") in versions
        and (last_screened is None or e.time > last_screened)
    ]


def start_check(store: Store, by: str, size: int = DEFAULT_SAMPLE) -> MissRate:
    """Draw and record a sample for the miss-rate check.

    The sample is the first ``size`` of :func:`agent_alone_excludes` in a seeded order (the slug,
    the screening's protocol version and how many samples were ever drawn in the project, so a
    draw after a send-back or a re-screen never repeats an earlier one's order), or all of them if
    fewer.
    A further sample, once the earlier ones are decided, extends the check: :func:`miss_rate`
    pools them.

    Raises:
        DecisionError: ``by`` is not a person's id.
        MissRateError: ``size`` is not between 1 and :data:`MAX_SAMPLE`.
        TransitionError: the agent has excluded no paper on its own, an earlier sample still
            has papers to decide, the review screens with two reviewers (every record is decided
            by a person, blind, so there is nothing the agent excluded alone), or a blind check is
            pending (its papers must be labelled before any agent verdict is shown).
    """
    require_person(by)
    if is_dual(store):
        raise TransitionError(
            "a two-reviewer review has no miss-rate check: a person screens every record blind, "
            "so the agent excludes none on its own"
        )
    if pending_check(store):
        raise TransitionError(
            "finish the blind check first (label its papers, then run the filter so it is "
            "recorded): a miss-rate sample shows the agent's verdicts"
        )
    if not 1 <= size <= MAX_SAMPLE:
        raise MissRateError(f"the sample size is between 1 and {MAX_SAMPLE}, not {size}")
    latest = miss_rate(store)
    if latest is not None and not latest.complete:
        raise TransitionError(
            f"the miss-rate check started by {latest.by} still has "
            f"{len(latest.remaining)} papers to decide; finish it before drawing more"
        )
    population = agent_alone_excludes(store)
    if not population:
        raise TransitionError(
            "there is nothing to check: the agent has excluded no paper that a person has not "
            "decided"
        )
    seed = f"{store.slug}:miss-rate-v{screening_base(store)}:{len(_all_starts(store)) + 1}"
    sample = seeded_order(seed, population)[:size]
    store.append(
        "events",
        Event(
            kind=MISS_RATE_STARTED,
            stage=FILTER,
            by=by,
            data={
                "papers": sample,
                "population": len(population),
                "seed": seed,
                "protocol_version": store.meta.protocol_version,
            },
        ),
    )
    found = miss_rate(store)
    if found is None:  # the event just written is in scope by construction
        raise RuntimeError("the miss-rate sample was recorded but cannot be read back")
    return found


def superseded_checks(store: Store) -> int:
    """How many samples were drawn for an earlier screening and no longer count (see
    :func:`_starts`); the methods section says so instead of saying none was ever checked."""
    return len(_all_starts(store)) - len(_starts(store))


def miss_rate(store: Store) -> MissRate | None:
    """The miss-rate check of the current screening and what it shows so far; ``None`` when no
    sample was drawn for it (none at all, or only before a send-back or under other criteria).

    Samples are pooled: each later one was drawn at random from the excludes the earlier ones
    left, so together they are one random sample of the first population."""
    starts = _starts(store)
    if not starts:
        return None
    human = latest_human_decisions(store, FILTER)
    sample: list[str] = []
    checked: list[str] = []
    for start in starts:
        for paper in (str(p) for p in start.data.get("papers", [])):
            if paper in sample:
                continue
            sample.append(paper)
            if paper in human and human[paper].time > start.time:
                checked.append(paper)
    misses = tuple(p for p in checked if human[p].decision != "exclude")
    found_unsure = sum(1 for p in misses if human[p].decision == "unsure")
    # less the hidden verdicts: what the person may not see is not counted for them either
    shown = shown_final_decisions(store, FILTER)
    included = sum(1 for f in shown.values() if _included(f.decision))
    unchecked = len(agent_alone_excludes(store))
    rate = low = high = recall = recall_low = recall_high = None
    if checked:
        n = len(checked)
        rate = len(misses) / n
        low, high = wilson(len(misses), n)
        recall, recall_low, recall_high = (
            _recall(included + found_unsure, share * unchecked) for share in (rate, high, low)
        )
    first = starts[0]
    return MissRate(
        started=first.time,
        by=first.by or "",
        draws=len(starts),
        sample=tuple(sample),
        population=int(first.data.get("population", len(sample))),
        checked=tuple(checked),
        misses=misses,
        checkers=tuple(sorted({human[p].by for p in checked})),
        unchecked_excludes=unchecked,
        included=included,
        found_unsure=found_unsure,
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
