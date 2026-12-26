"""The cost agent: what an agent run will cost before it starts (H13-5, SPEC §7 H13).

It is a deterministic estimator, not an LLM: an LLM guessing costs would itself cost money and be
less exact than arithmetic on the project's own numbers. For a run it counts the items still to
do (papers, studies, or one call for a run that drafts a single document), takes the tokens one
agent run used at that checkpoint, and prices them for each model in the price table
(:data:`~literate.runtime.cost.DEFAULT_PRICES`).

Tokens per item are the tokens of the run's past ``agent.run`` events (its own agent at its
checkpoint) divided by the items they did (``source: history``), else the run's default in
:data:`RUNS` (``source: defaults``; for a review, sized from the text of the papers to do); the
range is :data:`LOW_FACTOR` to :data:`HIGH_FACTOR` times
that. The defaults, the range and ``fits`` are documented in ``docs/architecture.md`` ("Budget
warnings and the cost estimate"). The estimate never stops a run; the tracker still refuses a
call past the budget (SPEC §3.4).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.answers import REVIEW_AGENT, answered_papers
from literate.core.appraisal import APPRAISAL_AGENT, included_studies
from literate.core.decisions import (
    FILTER,
    FILTER_AGENT,
    FULLTEXT_AGENT,
    final_decisions,
    fulltext_candidates,
    latest_agent_decisions,
)
from literate.core.fulltext import review_papers
from literate.core.model_check import MODEL_CHECK_AGENT, check_size, checked_papers
from literate.core.overturns import GUIDE_AGENT, stale_decisions
from literate.core.protocol import protocol_from_yaml
from literate.core.stages import FULLTEXT
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.runtime.cost import DEFAULT_PRICES, CostTracker

AGENT_RUN = "agent.run"  # literate.stages.base.AGENT_RUN; core does not import the stages
LOW_FACTOR = 0.75
"""The low end of a range: three quarters of the tokens per item."""
HIGH_FACTOR = 1.5
"""The high end of a range: one and a half times the tokens per item (a retry, a long paper)."""
CRITERIA_TRIAL_PAPERS = 10  # literate.stages.criteria_trial.MAX_PAPERS
LEARNING_POOL = 40  # literate.core.learning.POOL_SIZE
CRITERIA_TRIED = "criteria.tried"  # literate.stages.criteria_trial.CRITERIA_TRIED
LEARNING_ROUND = "learning.round"  # literate.core.learning.LEARNING_ROUND

REVIEW_TEXT_CHARS = 60_000  # literate.stages.review.MAX_TEXT_CHARS
REVIEW_TOKENS_PER_CHAR = 2.0
"""Input tokens a review spends per character of a paper's text it sends. A measured ratio, not
a count of sends: in two live benchmark runs the input tokens were 7.1 and 9.5 times the text's
(taken as a quarter token per character), so about eight times, or 2.0 per character. It covers
the paper sent again with each model call of the first run (two to six), the prompt and
questions, tool results, the repair run's pages, and the error of the quarter-token guess
(#666)."""
REVIEW_TOKENS_OUT = 3_000
"""Output tokens per reviewed paper (2,819 and 3,293 in the same two runs)."""
REVIEW_SIZED_PAPERS = 50
"""The most papers whose text is read to size a review estimate, so the route stays cheap."""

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


def _to_review(store: Store) -> list[str]:
    """The papers to review that have no answers yet, in the review's order."""
    version = store.meta.protocol_version
    if version < 1:
        return []
    answered = answered_papers(store, protocol_from_yaml(store.read_version("protocol", version)))
    return [p for p in review_papers(store) if p not in answered]


def _unanswered(store: Store) -> int:
    return len(_to_review(store))


def _review_tokens(store: Store) -> tuple[int, int] | None:
    """The review run's tokens per paper from the text of the papers still to review (#666): the
    mean characters the review sends of a paper (at most :data:`REVIEW_TEXT_CHARS`) times
    :data:`REVIEW_TOKENS_PER_CHAR`, over at most :data:`REVIEW_SIZED_PAPERS` papers. ``None``
    when no paper to review has text that can be read."""
    sent = []
    for paper in _to_review(store)[:REVIEW_SIZED_PAPERS]:
        try:
            pages = store.read_pages(paper)
        except UnknownRecordError:
            continue
        chars = sum(len(p.text.strip()) for p in pages)
        if chars:
            sent.append(min(chars, REVIEW_TEXT_CHARS))
    if not sent:
        return None
    return round(REVIEW_TOKENS_PER_CHAR * sum(sent) / len(sent)), REVIEW_TOKENS_OUT


def _screened(store: Store) -> int:
    """Papers the filter agent has screened so far: its decisions, and the papers it tried for
    learning rounds (a pool records no decision)."""
    decisions = sum(
        1 for d in store.read("decisions") if d.stage == FILTER and d.by == FILTER_AGENT
    )
    pools = sum(
        len(e.data.get("pool") or [])
        for e in store.read("events")
        if e.kind == LEARNING_ROUND and e.by == FILTER_AGENT
    )
    return decisions + pools


def _tried(store: Store) -> int:
    """Papers tried by criteria trials so far (a row each)."""
    events = store.read("events")
    return sum(len(e.data.get("rows") or []) for e in events if e.kind == CRITERIA_TRIED)


def _fulltext_done(store: Store) -> int:
    return sum(1 for d in store.read("decisions") if d.stage == FULLTEXT and d.by == FULLTEXT_AGENT)


def _answered(store: Store) -> int:
    return len({a.paper_id for a in store.read("answers") if a.by == REVIEW_AGENT})


def _appraised(store: Store) -> int:
    from literate.core.appraisal import standing  # avoids an import cycle

    # a study a relink left behind is appraised again, so it does not count (#772)
    return len({a.study_id for a in standing(store) if a.by == APPRAISAL_AGENT})


@dataclass(frozen=True)
class RunKind:
    """How one agent run is estimated: its checkpoint, what it counts, its default tokens, the
    agent whose past runs are its history and how many items those runs did."""

    checkpoint: str
    unit: str
    count: Callable[[Store], int]
    tokens_in: int
    tokens_out: int
    agent: str | None = None
    """The ``by`` of its ``agent.run`` events; ``None`` when another kind of run records the same
    agent at the same checkpoint, so its history cannot be told apart: the defaults are used."""
    done: Callable[[Store], int] | None = None
    """Items its past runs did; ``None`` for a one-document run (one item per run)."""
    sized: Callable[[Store, int], int] | None = None
    """Items a run of a requested size would do, for a run that takes one (the model check);
    ``None`` when the run's size is not the caller's to choose."""
    sized_tokens: Callable[[Store], tuple[int, int] | None] | None = None
    """Default tokens per item taken from the project (the size of the papers to do), used when
    there is no history; when it is ``None`` or returns ``None``, ``tokens_in`` and ``tokens_out``
    are the default."""


RUNS: dict[str, RunKind] = {
    # the scoping draft, its interview turns and the exploration are all scoping-agent at scoping
    "scoping": RunKind("scoping", "run", _one, 12_000, 3_000),
    "scoping.explore": RunKind("scoping", "run", _one, 20_000, 4_000),
    "scoping.criteria_trial": RunKind(
        "scoping", "paper", _papers(CRITERIA_TRIAL_PAPERS), 3_000, 500, FILTER_AGENT, _tried
    ),
    "gather.search": RunKind("gather.search", "run", _one, 15_000, 3_000, "query-agent"),
    "gather.snowball": RunKind("gather.snowball", "run", _one, 20_000, 3_000, "snowball-agent"),
    "screening.guide_draft": RunKind(FILTER, "run", _one, 10_000, 3_000, GUIDE_AGENT),
    "filter": RunKind(FILTER, "paper", _unscreened, 3_000, 500, FILTER_AGENT, _screened),
    "screening.rescreen": RunKind(
        FILTER, "paper", lambda s: len(stale_decisions(s)), 3_000, 500, FILTER_AGENT, _screened
    ),
    "screening.round": RunKind(
        FILTER, "paper", _papers(LEARNING_POOL), 3_000, 500, FILTER_AGENT, _screened
    ),
    # a model check's runs are model-check-agent's, so the filter agent's history stays its own
    "screening.model_check": RunKind(
        FILTER, "paper", check_size, 3_000, 500, MODEL_CHECK_AGENT, checked_papers, check_size
    ),
    "filter.fulltext": RunKind(
        FULLTEXT, "report", _fulltext_left, 15_000, 800, FULLTEXT_AGENT, _fulltext_done
    ),
    # the flat default is a paper of 50,000 characters; the papers' own text sizes it when read
    "review": RunKind(
        "review",
        "paper",
        _unanswered,
        100_000,
        REVIEW_TOKENS_OUT,
        REVIEW_AGENT,
        _answered,
        sized_tokens=_review_tokens,
    ),
    "appraisal": RunKind(
        "appraisal",
        "study",
        lambda s: len(included_studies(s)),
        15_000,
        2_000,
        APPRAISAL_AGENT,
        _appraised,
    ),
    "synthesis_plan": RunKind("synthesis", "run", _one, 15_000, 3_000, "synthesis-plan-agent"),
    "certainty": RunKind("synthesis", "run", _one, 15_000, 3_000, "certainty-agent"),
    "synthesis": RunKind("synthesis", "run", _one, 30_000, 6_000, "synthesis-agent"),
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
    price_source: Literal["table", "fallback", "free", "connection", "unpriced"]
    """``connection``: the model connection's own prices; ``unpriced``: a connection without
    prices, priced from the table (or the fallback) as a guess (H13-6a)."""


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


def tokens_per_item(store: Store, kind: RunKind) -> tuple[int, int, int] | None:
    """``(input, output, runs)``: the tokens of ``kind``'s past runs (its agent's ``agent.run``
    events at its checkpoint with tokens recorded) divided by the items they did, so a retry or
    a repair run counts toward its item; and how many runs there were. ``None`` when there are
    none, or when ``kind`` has no agent of its own."""
    if kind.agent is None:
        return None
    runs = [
        (int(e.data.get("tokens_in") or 0), int(e.data.get("tokens_out") or 0))
        for e in store.read("events")
        if e.kind == AGENT_RUN and e.stage == kind.checkpoint and e.by == kind.agent
    ]
    # a run with no recorded usage is dropped, but its item (if it decided one) still counts in
    # `done` below, pulling the mean down a little; rare, since a run that raised decides nothing
    runs = [r for r in runs if r[0] + r[1] > 0]
    if not runs:
        return None
    items = (kind.done(store) if kind.done is not None else 0) or len(runs)
    return round(sum(r[0] for r in runs) / items), round(sum(r[1] for r in runs) / items), len(runs)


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
    connection: Literal["connection", "unpriced"] | None = None,
    size: int | None = None,
) -> CostEstimate:
    """The cost estimate of ``run`` on ``store``, priced with ``tracker``'s prices and budget.

    ``model`` is the model the review would run with (``None`` when the runtime names none);
    ``free`` when its runtime costs nothing (the ``local`` runtime on the person's machine): the
    configured row is then zero, named ``model`` or ``"local"``, and the run fits.
    ``connection`` when the review runs on a model connection that is not free (H13-6a): the
    configured row's price source is ``connection`` (its prices are in ``tracker``) or
    ``unpriced``, and an unpriced run only ``maybe`` fits.
    ``size`` is the size asked for, for a run that takes one (``screening.model_check``): its
    items are then what a run of that size would do, not its default's.

    Raises:
        KeyError: ``run`` is not one of :data:`RUNS`.
        ValueError: ``size`` is given for a run that does not take one.
    """
    kind = RUNS[run]
    if size is not None and kind.sized is None:
        raise ValueError(f"the agent run {run!r} does not take a size")
    items = kind.count(store) if size is None or kind.sized is None else kind.sized(store, size)
    history = tokens_per_item(store, kind)
    if history is not None:
        t_in, t_out, n = history
    else:
        sized = kind.sized_tokens(store) if kind.sized_tokens is not None else None
        t_in, t_out = sized if sized is not None else (kind.tokens_in, kind.tokens_out)
        n = 0

    def priced(name: str, configured: bool) -> ModelEstimate:
        cost = 0.0 if configured and free else items * tracker.cost_of(name, t_in, t_out)
        source: Literal["table", "fallback", "free", "connection", "unpriced"] = "table"
        if configured and free:
            source = "free"
        elif configured and connection is not None:
            source = connection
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
    named = model if model is not None else "local" if free else None
    rows = ([priced(named, True)] if named is not None else []) + others
    left = tracker.remaining()
    mine = rows[0] if named is not None else None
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
        fits=(
            fits(mine.low_usd, mine.high_usd, left)
            if mine is not None and mine.price_source != "unpriced"
            else "maybe"
        ),
    )
