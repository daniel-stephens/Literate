"""Cost tracker and budget (issue #8, H0-4)."""

from pathlib import Path

import pytest

from literate.core.models import CostRecord
from literate.core.store import ProjectStore
from literate.runtime.cost import (
    BUDGET_ENV,
    DEFAULT_BUDGET_USD,
    DEFAULT_PRICES,
    FALLBACK_PRICE,
    BudgetExceededError,
    CostTracker,
    budget_from_env,
)


@pytest.fixture(autouse=True)
def _no_budget_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BUDGET_ENV, raising=False)


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


def test_record_appends_cost_record(store: ProjectStore) -> None:
    tracker = CostTracker(store, budget_usd=1.0)
    assert tracker.spent_usd == 0.0
    assert tracker.remaining() == 1.0
    record = tracker.record(
        runtime="fake",
        model="gpt-4o-mini",
        tokens_in=1_000_000,
        tokens_out=100_000,
        stage="scoping",
        prompt_hash="abc",
        protocol_version=2,
    )
    assert isinstance(record, CostRecord)
    assert record.usd == pytest.approx(0.15 + 0.06)
    assert tracker.spent_usd == pytest.approx(0.21)
    assert tracker.remaining() == pytest.approx(0.79)
    logged = store.read("costs")
    assert len(logged) == 1
    assert logged[0].model == "gpt-4o-mini"
    assert logged[0].stage == "scoping"
    assert logged[0].prompt_hash == "abc"
    assert logged[0].protocol_version == 2
    assert logged[0].runtime == "fake"
    assert tracker.cost_of("fake-1", 10_000, 10_000) == 0.0


def test_tracker_resumes_from_costs_log(store: ProjectStore) -> None:
    first = CostTracker(store, budget_usd=1.0)
    first.record(
        runtime="fake", model="gpt-4o", tokens_in=100_000, tokens_out=0, stage=None, prompt_hash="h"
    )
    second = CostTracker(ProjectStore.open(store.path.parent, "demo"), budget_usd=1.0)
    assert second.spent_usd == pytest.approx(0.25)
    assert second.remaining() == pytest.approx(0.75)


def test_check_refuses_call_over_budget(store: ProjectStore) -> None:
    tracker = CostTracker(store, budget_usd=0.5)
    # 100k in + 10k out on gpt-4o = 0.25 + 0.10 = 0.35: fits
    assert tracker.check("gpt-4o", 100_000, 10_000) == pytest.approx(0.35)
    tracker.record(
        runtime="fake",
        model="gpt-4o",
        tokens_in=100_000,
        tokens_out=10_000,
        stage=None,
        prompt_hash="h",
    )
    with pytest.raises(BudgetExceededError) as info:
        tracker.check("gpt-4o", 100_000, 10_000)  # another 0.35 would reach 0.70 > 0.5
    assert info.value.spent_usd == pytest.approx(0.35)
    assert info.value.budget_usd == 0.5
    assert info.value.estimated_usd == pytest.approx(0.35)
    assert "past the budget" in str(info.value)
    assert len(store.read("costs")) == 1  # the refused call was not recorded
    assert tracker.check("gpt-4o", 10_000, 1_000) == pytest.approx(0.035)  # smaller call still fits
    # exactly reaching the budget is allowed; crossing it is not
    exact = CostTracker(store, budget_usd=0.35 + 0.35)
    assert exact.check("gpt-4o", 100_000, 10_000) == pytest.approx(0.35)
    zero = CostTracker(store, budget_usd=0.35)
    with pytest.raises(BudgetExceededError):
        zero.check("gpt-4o", 1, 0)
    assert zero.check("fake-1", 1_000_000, 1_000_000) == 0.0  # free calls always fit


def test_unknown_model_uses_fallback_price(store: ProjectStore) -> None:
    tracker = CostTracker(store, budget_usd=100.0)
    assert not tracker.is_known_model("gpt-9-ultra")
    assert tracker.price_of("gpt-9-ultra") == FALLBACK_PRICE
    assert FALLBACK_PRICE[0] >= max(p[0] for p in DEFAULT_PRICES.values())
    assert FALLBACK_PRICE[1] >= max(p[1] for p in DEFAULT_PRICES.values())
    record = tracker.record(
        runtime="openai",
        model="gpt-9-ultra",
        tokens_in=1_000_000,
        tokens_out=0,
        stage=None,
        prompt_hash="h",
    )
    assert record.usd == FALLBACK_PRICE[0]
    assert record.model == "gpt-9-ultra"  # the name stays grouping-friendly
    assert record.price_source == "fallback"
    assert store.read("costs")[-1].price_source == "fallback"
    known = tracker.record(
        runtime="openai", model="gpt-4o", tokens_in=1, tokens_out=0, stage=None, prompt_hash="h"
    )
    assert known.price_source == "table"
    priced = CostTracker(store, budget_usd=100.0, prices={"gpt-9-ultra": (1.0, 2.0)})
    assert priced.is_known_model("gpt-9-ultra")
    assert priced.cost_of("gpt-9-ultra", 1_000_000, 1_000_000) == pytest.approx(3.0)


def test_dated_model_names_resolve_to_their_base_price(store: ProjectStore) -> None:
    tracker = CostTracker(store, budget_usd=100.0)
    assert tracker.resolve_model("gpt-4o-mini-2024-07-18") == "gpt-4o-mini"
    assert tracker.resolve_model("gpt-4o-2024-08-06") == "gpt-4o"
    assert tracker.resolve_model("gpt-4o") == "gpt-4o"
    assert tracker.price_of("gpt-4o-mini-2024-07-18") == DEFAULT_PRICES["gpt-4o-mini"]
    assert tracker.is_known_model("o3-2025-04-16")
    # only a trailing snapshot date is stripped: variants are never priced as their base
    for variant in [
        "gpt-4o-minimal",
        "gpt-4ox",
        "gpt-9-ultra",
        "gpt-5-turbo",
        "o3-mega",
        "o4-mini-x",
    ]:
        assert tracker.resolve_model(variant) is None, variant
        assert tracker.price_of(variant) == FALLBACK_PRICE
    assert tracker.resolve_model("gpt-5-turbo-2026-01-01") is None  # unknown base stays unknown
    # the expensive variants are listed, so they are priced at their own rate, not the base's
    assert tracker.price_of("gpt-5-pro") == DEFAULT_PRICES["gpt-5-pro"] != DEFAULT_PRICES["gpt-5"]
    assert tracker.price_of("o3-pro-2025-06-10") == DEFAULT_PRICES["o3-pro"] != DEFAULT_PRICES["o3"]
    assert tracker.price_of("o3-deep-research") != DEFAULT_PRICES["o3"]
    assert tracker.cost_of("gpt-5-pro", 1_000_000, 0) > tracker.cost_of("gpt-5", 1_000_000, 0) * 10
    # the pre-call estimate and the post-call record agree for a dated name
    estimate = tracker.check("gpt-4o-mini", 1_000_000, 100_000)
    record = tracker.record(
        runtime="openai",
        model="gpt-4o-mini-2024-07-18",
        tokens_in=1_000_000,
        tokens_out=100_000,
        stage=None,
        prompt_hash="h",
    )
    assert record.usd == pytest.approx(estimate)
    assert record.price_source == "table"
    assert record.model == "gpt-4o-mini-2024-07-18"


def test_anthropic_snapshot_ids(store: ProjectStore) -> None:
    tracker = CostTracker(store, budget_usd=100.0)
    assert tracker.resolve_model("claude-haiku-4-5-20251001") == "claude-haiku-4-5"
    assert tracker.price_of("claude-haiku-4-5-20251001") == DEFAULT_PRICES["claude-haiku-4-5"]
    assert tracker.price_of("claude-sonnet-4-5-20250929") == DEFAULT_PRICES["claude-sonnet-4-5"]
    assert tracker.resolve_model("claude-haiku-4-5-2025100") is None  # not an 8-digit date
    assert DEFAULT_PRICES["claude-haiku-5-5"] == (0.50, 2.50)  # the long-prompt tier
    record = tracker.record(
        runtime="anthropic",
        model="claude-haiku-4-5-20251001",
        tokens_in=1_000_000,
        tokens_out=0,
        stage=None,
        prompt_hash="h",
    )
    assert record.price_source == "table"
    assert record.usd == pytest.approx(DEFAULT_PRICES["claude-haiku-4-5"][0])


def test_budget_from_env(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    assert budget_from_env() == DEFAULT_BUDGET_USD == 25.0
    assert CostTracker(store).budget_usd == 25.0
    monkeypatch.setenv(BUDGET_ENV, "")
    assert budget_from_env() == 25.0
    monkeypatch.setenv(BUDGET_ENV, "3.5")
    assert budget_from_env() == 3.5
    assert CostTracker(store).budget_usd == 3.5
    assert CostTracker(store, budget_usd=0.1).budget_usd == 0.1  # explicit argument wins
    for bad in ["abc", "-1", "nan", "inf", "-inf"]:
        monkeypatch.setenv(BUDGET_ENV, bad)
        with pytest.raises(ValueError, match=BUDGET_ENV):
            budget_from_env()
    for bad_value in [-5, float("nan"), float("inf")]:
        with pytest.raises(ValueError, match="finite, non-negative"):
            CostTracker(store, budget_usd=bad_value)


@pytest.mark.parametrize(
    ("reported", "expected"),
    [(None, 0.21), (0.5, 0.5), (0.01, 0.21)],
)
def test_record_charges_the_larger_of_reported_and_table(
    store: ProjectStore, reported: float | None, expected: float
) -> None:
    tracker = CostTracker(store, budget_usd=5.0)
    record = tracker.record(
        runtime="claude_agent_sdk",
        model="gpt-4o-mini",
        tokens_in=1_000_000,
        tokens_out=100_000,
        stage="review",
        prompt_hash="abc",
        reported_usd=reported,
    )
    assert record.usd == pytest.approx(expected)
    assert tracker.spent_usd == pytest.approx(expected)
