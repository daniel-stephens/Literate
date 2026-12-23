"""Budget warnings at 80% and 95% during a run, and the refusal past the budget (H13-5a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from literate.core.flow import ProjectFlow
from literate.runtime.cost import BUDGET_WARNING, BudgetExceededError, CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.filter import run_filter
from tests.stages.test_filter import MORE, PAPERS, _output, _to_filter, label_sample

PRICES = {"metered": (1.0, 0.0)}
"""$1 per million input tokens and nothing for output, so a turn of a million input tokens costs
exactly $1 while the tracker's pre-call estimate (the prompt's size) stays a fraction of a cent."""


def _library(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "big", "Big library", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    label_sample(flow)
    return flow


def _run(flow: ProjectFlow, budget: float) -> tuple[Any, CostTracker]:
    tracker = CostTracker(flow.store, budget_usd=budget, prices=PRICES)
    turn = FakeTurn.final(_output(), tokens_in=1_000_000, tokens_out=0)
    runtime = FakeRuntime(lambda messages: turn, tracker, model="metered")
    return run_filter(flow, runtime, tracker), tracker


def _warnings(flow: ProjectFlow) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == BUDGET_WARNING]


def test_a_run_warns_once_at_80_and_once_at_95_percent(tmp_path: Path) -> None:
    flow = _library(tmp_path)
    outcome, tracker = _run(flow, budget=20.0)  # 22 papers at $1 each: 20 fit
    assert not outcome.ok and outcome.stop_reason == "budget"
    warnings = _warnings(flow)
    assert [w.data["threshold"] for w in warnings] == [0.8, 0.95]
    assert [w.data["spent_usd"] for w in warnings] == [16.0, 19.0]  # the call that crossed it
    assert all(w.stage == "filter" and w.data["budget_usd"] == 20.0 for w in warnings)
    assert warnings[0].data["message"] == "80% of the budget is spent: $16.00 of $20.00"
    events = [e.kind for e in flow.store.read("events")]
    assert events.index(BUDGET_WARNING) < events.index("stage.fail")  # live, during the run
    _run(flow, budget=20.0)  # a second run on the same budget: refused again, no new warning
    assert len(_warnings(flow)) == 2


def test_the_tracker_refuses_a_call_past_the_budget_through_a_run(tmp_path: Path) -> None:
    flow = _library(tmp_path)
    outcome, tracker = _run(flow, budget=20.0)
    assert not outcome.ok and outcome.stop_reason == "budget"
    costs = flow.store.read("costs")
    assert len(costs) == 20 and tracker.spent_usd == 20.0  # never past the budget
    assert sum(c.usd for c in costs) <= tracker.budget_usd
    assert flow.machine.status == "failed"
    try:
        tracker.check("metered", 10, 0)
    except BudgetExceededError as exc:
        assert exc.spent_usd == 20.0 and exc.budget_usd == 20.0
    else:  # pragma: no cover - the refusal is the point
        raise AssertionError("a call past the budget was not refused")


def _charge(tracker: CostTracker, usd: float) -> None:
    tracker.record(
        runtime="fake",
        model="metered",
        tokens_in=round(usd * 1_000_000),
        tokens_out=0,
        stage="review",
        prompt_hash="h",
    )


def test_a_warning_is_not_repeated_by_another_tracker_but_is_for_a_new_budget(
    tmp_path: Path,
) -> None:
    flow = ProjectFlow.create(tmp_path, "w", "Warnings", "scoping")
    first = CostTracker(flow.store, budget_usd=10.0, prices=PRICES)
    _charge(first, 9.6)  # both thresholds in one call: one event each
    assert [w.data["threshold"] for w in _warnings(flow)] == [0.8, 0.95]
    second = CostTracker(flow.store, budget_usd=10.0, prices=PRICES)
    _charge(second, 0.1)
    assert len(_warnings(flow)) == 2
    raised = CostTracker(flow.store, budget_usd=12.0, prices=PRICES)
    _charge(raised, 0.0)  # 9.7 of 12 is 80.8%: the new budget's 80% warns
    assert [w.data["budget_usd"] for w in _warnings(flow)] == [10.0, 10.0, 12.0]


def test_a_budget_of_nothing_never_warns(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "z", "Zero", "scoping")
    tracker = CostTracker(flow.store, budget_usd=0.0, prices={"free": (0.0, 0.0)})
    tracker.record(
        runtime="fake", model="free", tokens_in=5, tokens_out=5, stage=None, prompt_hash="h"
    )
    assert _warnings(flow) == []
