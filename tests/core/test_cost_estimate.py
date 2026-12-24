"""The cost agent: a deterministic estimate of a run's cost before it starts (H13-5a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.cost_estimate import (
    AGENT_RUN,
    CRITERIA_TRIAL_PAPERS,
    HIGH_FACTOR,
    LEARNING_POOL,
    LOW_FACTOR,
    RUNS,
    CostEstimate,
    estimate_run,
    fits,
)
from literate.core.flow import ProjectFlow
from literate.core.models import Event, PaperRecord
from literate.core.store_api import Store
from literate.runtime.cost import DEFAULT_PRICES, CostTracker


def _store(tmp_path: Path, papers: int) -> Store:
    flow = ProjectFlow.create(tmp_path, "est", "Estimate", "scoping")
    for n in range(papers):
        flow.store.write_paper(PaperRecord(id=f"p-{n:03d}", title=f"Paper {n}"))
    return flow.store


def _estimate(store: Store, model: str = "gpt-4o-mini", free: bool = False) -> CostEstimate:
    tracker = CostTracker(store, budget_usd=25.0)
    return estimate_run(store, "filter", tracker, runtime="openai", model=model, free=free)


def _high(estimate: CostEstimate, model: str) -> float:
    return next(e.high_usd for e in estimate.estimates if e.model == model)


def test_with_no_history_the_documented_defaults_are_used(tmp_path: Path) -> None:
    estimate = _estimate(_store(tmp_path, 10))
    kind = RUNS["filter"]
    assert estimate.source == "defaults" and estimate.history_runs == 0
    assert (estimate.tokens_in_per_item, estimate.tokens_out_per_item) == (3_000, 500)
    assert (kind.tokens_in, kind.tokens_out) == (3_000, 500)
    price_in, price_out = DEFAULT_PRICES["gpt-4o-mini"]
    per_paper = (3_000 * price_in + 500 * price_out) / 1_000_000
    mine = estimate.estimates[0]
    assert mine.model == "gpt-4o-mini" and mine.configured and mine.price_source == "table"
    assert mine.low_usd == pytest.approx(10 * per_paper * LOW_FACTOR)
    assert mine.high_usd == pytest.approx(10 * per_paper * HIGH_FACTOR)


def test_the_estimate_scales_with_the_papers_and_the_price(tmp_path: Path) -> None:
    ten = _estimate(_store(tmp_path / "a", 10))
    forty = _estimate(_store(tmp_path / "b", 40))
    assert (ten.items, forty.items) == (10, 40)
    assert _high(forty, "gpt-4o-mini") == pytest.approx(4 * _high(ten, "gpt-4o-mini"))
    # gpt-4o costs 2.5/10 per million against gpt-4o-mini's 0.15/0.60: 16.67 times as much
    assert _high(ten, "gpt-4o") == pytest.approx(_high(ten, "gpt-4o-mini") * 2.5 / 0.15)
    assert {e.model for e in ten.estimates} == set(DEFAULT_PRICES) - {"fake-1"}
    others = [e.high_usd for e in ten.estimates[1:]]
    assert others == sorted(others) and not any(e.configured for e in ten.estimates[1:])


def test_papers_the_agent_has_screened_are_not_counted(tmp_path: Path) -> None:
    from literate.core.models import Decision

    store = _store(tmp_path, 5)
    store.append(
        "decisions",
        Decision(
            paper_id="p-000",
            stage="filter",
            decision="include",
            criterion="I1",
            reason="r",
            by="filter-agent",
            confidence=0.9,
            protocol_version=store.meta.protocol_version,
        ),
    )
    assert _estimate(store).items == 4


def test_recorded_agent_runs_give_the_tokens_per_paper(tmp_path: Path) -> None:
    store = _store(tmp_path, 10)
    for tokens_in, tokens_out in ((1_000, 100), (3_000, 300)):
        data = {"tokens_in": tokens_in, "tokens_out": tokens_out, "usage_known": True}
        store.append("events", Event(kind=AGENT_RUN, stage="filter", by="filter-agent", data=data))
    unknown = {"tokens_in": 0, "tokens_out": 0, "usage_known": False}  # a runtime that raised
    store.append("events", Event(kind=AGENT_RUN, stage="filter", by="filter-agent", data=unknown))
    elsewhere = {"tokens_in": 90_000, "tokens_out": 9_000, "usage_known": True}
    store.append("events", Event(kind=AGENT_RUN, stage="review", by="review-agent", data=elsewhere))
    estimate = _estimate(store)
    assert estimate.source == "history" and estimate.history_runs == 2
    assert (estimate.tokens_in_per_item, estimate.tokens_out_per_item) == (2_000, 200)
    per_paper = (2_000 * 0.15 + 200 * 0.60) / 1_000_000
    assert estimate.estimates[0].high_usd == pytest.approx(10 * per_paper * HIGH_FACTOR)


def test_budget_spent_left_and_whether_it_fits(tmp_path: Path) -> None:
    store = _store(tmp_path, 100)
    tracker = CostTracker(store, budget_usd=1.0)
    tracker.record(
        runtime="openai",
        model="gpt-4o",
        tokens_in=100_000,
        tokens_out=0,
        stage="scoping",
        prompt_hash="h",
    )  # $0.25
    estimate = estimate_run(store, "filter", tracker, runtime="openai", model="gpt-4o")
    assert (estimate.budget_usd, estimate.spent_usd, estimate.left_usd) == (1.0, 0.25, 0.75)
    assert estimate.fits == "no"  # 100 papers on gpt-4o: about $1.5 at the low end
    cheap = estimate_run(store, "filter", tracker, runtime="openai", model="gpt-4o-mini")
    assert cheap.fits == "yes"
    assert (fits(1.0, 2.0, 3.0), fits(1.0, 2.0, 1.5), fits(1.0, 2.0, 0.5)) == ("yes", "maybe", "no")


def test_an_unlisted_model_is_priced_at_the_fallback_and_local_is_free(tmp_path: Path) -> None:
    store = _store(tmp_path, 3)
    unlisted = _estimate(store, model="my-model").estimates[0]
    assert unlisted.price_source == "fallback" and unlisted.high_usd > 0
    local = _estimate(store, model="llama3", free=True)
    assert local.estimates[0].price_source == "free" and local.estimates[0].high_usd == 0
    assert local.fits == "yes"


def test_a_single_document_run_is_one_item_and_every_run_answers(tmp_path: Path) -> None:
    store = _store(tmp_path, 3)
    tracker = CostTracker(store, budget_usd=25.0)
    for run in RUNS:
        estimate = estimate_run(store, run, tracker, runtime="openai", model="gpt-4o-mini")
        assert estimate.run == run and estimate.items >= 0
    synthesis = estimate_run(store, "synthesis", tracker, runtime="openai", model="gpt-4o-mini")
    assert synthesis.items == 1 and synthesis.unit == "run"
    trial = estimate_run(store, "scoping.criteria_trial", tracker, runtime=None, model=None)
    assert trial.items == 3 and trial.fits == "maybe" and not trial.estimates[0].configured


def test_the_copied_constants_match_the_stages() -> None:
    from literate.core.learning import POOL_SIZE
    from literate.stages.base import AGENT_RUN as STAGES_AGENT_RUN
    from literate.stages.criteria_trial import MAX_PAPERS

    assert (CRITERIA_TRIAL_PAPERS, LEARNING_POOL, AGENT_RUN) == (
        MAX_PAPERS,
        POOL_SIZE,
        STAGES_AGENT_RUN,
    )


def _run_event(store: Store, stage: str, by: str, tokens_in: int, tokens_out: int) -> None:
    data = {"tokens_in": tokens_in, "tokens_out": tokens_out, "usage_known": True}
    store.append("events", Event(kind=AGENT_RUN, stage=stage, by=by, data=data))


def _run(store: Store, run: str) -> CostEstimate:
    tracker = CostTracker(store, budget_usd=25.0)
    return estimate_run(store, run, tracker, runtime="openai", model="gpt-4o-mini")


def test_a_guide_draft_never_prices_screening_nor_screening_the_guide(tmp_path: Path) -> None:
    store = _store(tmp_path, 10)
    _run_event(store, "filter", "guide-agent", 10_000, 3_000)  # the guide is drafted first
    screening = _run(store, "filter")
    assert screening.source == "defaults" and screening.tokens_in_per_item == 3_000
    guide = _run(store, "screening.guide_draft")
    assert guide.source == "history" and (guide.tokens_in_per_item, guide.history_runs) == (
        10_000,
        1,
    )
    for _ in range(5):
        _run_event(store, "filter", "filter-agent", 2_000, 400)
    assert _run(store, "filter").tokens_in_per_item == 2_000  # screening's own runs only
    assert _run(store, "screening.guide_draft").tokens_in_per_item == 10_000


def test_runs_sharing_an_agent_at_scoping_use_their_defaults(tmp_path: Path) -> None:
    store = _store(tmp_path, 10)
    _run_event(store, "scoping", "scoping-agent", 2_000, 100)  # an interview turn
    _run_event(store, "scoping", "filter-agent", 1_000, 200)  # a criteria trial paper
    scoping, explore = _run(store, "scoping"), _run(store, "scoping.explore")
    assert (scoping.source, scoping.tokens_in_per_item) == ("defaults", 12_000)
    assert (explore.source, explore.tokens_in_per_item) == ("defaults", 20_000)
    trial = _run(store, "scoping.criteria_trial")
    assert (trial.source, trial.tokens_in_per_item) == ("history", 1_000)


def test_a_retry_counts_toward_its_paper(tmp_path: Path) -> None:
    from literate.core.models import Decision

    store = _store(tmp_path, 10)
    _run_event(store, "filter", "filter-agent", 3_000, 0)  # failed: retried
    _run_event(store, "filter", "filter-agent", 3_000, 600)
    _run_event(store, "filter", "filter-agent", 2_000, 400)
    for paper in ("p-000", "p-001"):
        decision = Decision(
            paper_id=paper,
            stage="filter",
            decision="include",
            criterion="I1",
            reason="r",
            by="filter-agent",
            confidence=0.9,
            protocol_version=store.meta.protocol_version,
        )
        store.append("decisions", decision)
    estimate = _run(store, "filter")  # 3 runs for 2 papers: 8,000 in and 1,000 out
    assert (estimate.tokens_in_per_item, estimate.tokens_out_per_item) == (4_000, 500)
    assert estimate.history_runs == 3 and estimate.items == 8


def test_the_local_runtime_fits_with_no_model_named(tmp_path: Path) -> None:
    store = _store(tmp_path, 1_000)
    tracker = CostTracker(store, budget_usd=0.01)
    estimate = estimate_run(store, "filter", tracker, runtime="local", model=None, free=True)
    mine = estimate.estimates[0]
    assert (mine.model, mine.configured, mine.price_source) == ("local", True, "free")
    assert mine.low_usd == mine.high_usd == 0 and estimate.fits == "yes"
    assert estimate.model is None
