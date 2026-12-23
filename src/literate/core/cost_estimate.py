"""The cost agent: what an agent run will cost before it starts (H13-5, SPEC §7 H13).

It is a deterministic estimator, not an LLM: an LLM guessing costs would itself cost money and be
less exact than arithmetic on the project's own numbers. For a run it counts the items still to
do (papers, studies, or one call for a run that drafts a single document), takes the tokens one
agent run used at that checkpoint, and prices them for each model in the price table
(:data:`~literate.runtime.cost.DEFAULT_PRICES`).

**Tokens per item.** The mean of the ``agent.run`` events already recorded at the run's checkpoint
with known usage (``source: history``); with none, the run's documented default in :data:`RUNS`
(``source: defaults``, listed in ``docs/architecture.md``). The defaults are rough and on the high
side, set from the prompt sizes of each stage: a paper's abstract and the protocol for screening
(3,000 in, 500 out per paper), page text for full text, extraction and appraisal (15,000 in), and
several tool-calling turns for an agent that drafts one document (10,000 to 30,000 in).

**The range.** ``low`` is :data:`LOW_FACTOR` times the per-item tokens, ``high`` is
:data:`HIGH_FACTOR` times (a retry, a longer paper). ``fits`` compares the configured model's range
with what is left of the budget: ``yes`` when the high end fits, ``maybe`` when only the low end
does, ``no`` otherwise. The estimate never stops a run; the tracker still refuses a call past the
budget (SPEC §3.4).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.answers import answered_papers
from literate.core.appraisal import included_studies
from literate.core.decisions import (
    FILTER,
    final_decisions,
    fulltext_candidates,
    latest_agent_decisions,
)
from literate.core.fulltext import review_papers
from literate.core.overturns import stale_decisions
from literate.core.protocol import protocol_from_yaml
from literate.core.stages import FULLTEXT
from literate.core.store_api import Store
from literate.runtime.cost import DEFAULT_PRICES, CostTracker

AGENT_RUN = "agent.run"  # literate.stages.base.AGENT_RUN; core does not import the stages
LOW_FACTOR = 0.75
"""The low end of a range: three quarters of the tokens per item."""
HIGH_FACTOR = 1.5
"""The high end of a range: one and a half times the tokens per item (a retry, a long paper)."""
CRITERIA_TRIAL_PAPERS = 10  # literate.stages.criteria_trial.MAX_PAPERS
LEARNING_POOL = 40  # literate.core.learning.POOL_SIZE

Fits = Literal["yes", "maybe", "no"]


def _one(store: Store) -> int:
    return 1


def _papers(limit: int) -> Callable[[Store], int]:
    return lambda store: min(limit, len(store.list_papers()))


def _unscreened(store: Store) -> int:
    decided = latest_agent_decisions(store)
    return sum(1 for p in store.list_papers() if p not in decided)


def _fulltext_left(store: Store) -> int:
    decided = final_decisions(store, FULLTEXT)
    return sum(1 for p in fulltext_candidates(store) if p not in decided)


def _unanswered(store: Store) -> int:
    version = store.meta.protocol_version
    if version < 1:
        return 0
    answered = answered_papers(store, protocol_from_yaml(store.read_version("protocol", version)))
    return sum(1 for p in review_papers(store) if p not in answered)


@dataclass(frozen=True)
class RunKind:
    """How one agent run is estimated: its checkpoint, what it counts and its default tokens."""

    checkpoint: str
    unit: str
    count: Callable[[Store], int]
    tokens_in: int
    tokens_out: int


RUNS: dict[str, RunKind] = {
    "scoping": RunKind("scoping", "run", _one, 12_000, 3_000),
    "scoping.explore": RunKind("scoping", "run", _one, 20_000, 4_000),
    "scoping.criteria_trial": RunKind(
        "scoping", "paper", _papers(CRITERIA_TRIAL_PAPERS), 3_000, 500
    ),
    "gather.search": RunKind("gather.search", "run", _one, 15_000, 3_000),
    "gather.snowball": RunKind("gather.snowball", "run", _one, 20_000, 3_000),
    "screening.guide_draft": RunKind(FILTER, "run", _one, 10_000, 3_000),
    "filter": RunKind(FILTER, "paper", _unscreened, 3_000, 500),
    "screening.rescreen": RunKind(FILTER, "paper", lambda s: len(stale_decisions(s)), 3_000, 500),
    "screening.round": RunKind(FILTER, "paper", _papers(LEARNING_POOL), 3_000, 500),
    "filter.fulltext": RunKind(FULLTEXT, "report", _fulltext_left, 15_000, 800),
    "review": RunKind("review", "paper", _unanswered, 15_000, 1_500),
    "appraisal": RunKind("appraisal", "study", lambda s: len(included_studies(s)), 15_000, 2_000),
    "synthesis_plan": RunKind("synthesis", "run", _one, 15_000, 3_000),
    "certainty": RunKind("synthesis", "run", _one, 15_000, 3_000),
    "synthesis": RunKind("synthesis", "run", _one, 30_000, 6_000),
}
"""Every agent run the job registry can start, by the name the estimate route takes."""


class ModelEstimate(BaseModel):
    """The cost range of a run on one model, in USD."""

    model_config = ConfigDict(frozen=True)

    model: str
    low_usd: float
    high_usd: float
    configured: bool
    """The model the review would run with."""
    price_source: Literal["table", "fallback", "free"]


class CostEstimate(BaseModel):
    """What a run will cost, the budget, what is spent and left, and whether the run fits."""

    model_config = ConfigDict(frozen=True)

    run: str
    checkpoint: str
    items: int
    unit: str
    tokens_in_per_item: int
    tokens_out_per_item: int
    source: Literal["history", "defaults"]
    history_runs: int
    runtime: str | None
    model: str | None
    estimates: tuple[ModelEstimate, ...]
    """The configured model first, then every other priced model, cheapest first."""
    budget_usd: float
    spent_usd: float
    left_usd: float
    fits: Fits


def tokens_per_item(store: Store, checkpoint: str) -> tuple[int, int, int] | None:
    """``(input, output, runs)``: the mean tokens of the ``agent.run`` events at ``checkpoint``
    whose usage is known, and how many there were; ``None`` when there are none."""
    runs = [
        (int(e.data.get("tokens_in") or 0), int(e.data.get("tokens_out") or 0))
        for e in store.read("events")
        if e.kind == AGENT_RUN and e.stage == checkpoint and e.data.get("usage_known", True)
    ]
    runs = [r for r in runs if r[0] + r[1] > 0]
    if not runs:
        return None
    n = len(runs)
    return round(sum(r[0] for r in runs) / n), round(sum(r[1] for r in runs) / n), n


def fits(low: float, high: float, left: float) -> Fits:
    """``yes`` when ``high`` fits in ``left``, ``maybe`` when only ``low`` does, else ``no``."""
    return "yes" if high <= left else "maybe" if low <= left else "no"


def estimate_run(
    store: Store,
    run: str,
    tracker: CostTracker,
    *,
    runtime: str | None,
    model: str | None,
    free: bool = False,
) -> CostEstimate:
    """The cost estimate of ``run`` on ``store``, priced with ``tracker``'s prices and budget.

    ``model`` is the model the review would run with (``None`` when the runtime names none);
    ``free`` when its runtime costs nothing (the ``local`` runtime on the person's machine).

    Raises:
        KeyError: ``run`` is not one of :data:`RUNS`.
    """
    kind = RUNS[run]
    items = kind.count(store)
    history = tokens_per_item(store, kind.checkpoint)
    t_in, t_out, n = history if history is not None else (kind.tokens_in, kind.tokens_out, 0)

    def priced(name: str, configured: bool) -> ModelEstimate:
        cost = 0.0 if configured and free else items * tracker.cost_of(name, t_in, t_out)
        source: Literal["table", "fallback", "free"] = "table"
        if configured and free:
            source = "free"
        elif not tracker.is_known_model(name):
            source = "fallback"
        return ModelEstimate(
            model=name,
            low_usd=round(cost * LOW_FACTOR, 6),
            high_usd=round(cost * HIGH_FACTOR, 6),
            configured=configured,
            price_source=source,
        )

    others = sorted(
        (priced(m, False) for m in DEFAULT_PRICES if m != model and not m.startswith("fake-")),
        key=lambda e: (e.high_usd, e.model),
    )
    rows = ([priced(model, True)] if model is not None else []) + others
    left = tracker.remaining()
    mine = rows[0] if model is not None else None
    return CostEstimate(
        run=run,
        checkpoint=kind.checkpoint,
        items=items,
        unit=kind.unit,
        tokens_in_per_item=t_in,
        tokens_out_per_item=t_out,
        source="history" if history is not None else "defaults",
        history_runs=n,
        runtime=runtime,
        model=model,
        estimates=tuple(rows),
        budget_usd=tracker.budget_usd,
        spent_usd=round(tracker.spent_usd, 6),
        left_usd=round(left, 6),
        fits=fits(mine.low_usd, mine.high_usd, left) if mine is not None else "maybe",
    )
