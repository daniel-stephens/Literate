"""Checking a model against the papers the person has already decided (H13-6b, #616)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.cost_estimate import RUNS, estimate_run, tokens_per_item
from literate.core.flow import ProjectFlow
from literate.core.guide import write_guide
from literate.core.model_check import (
    MODEL_CHECK_AGENT,
    MODEL_CHECKED,
    ModelCheckError,
    check_size,
    checked_papers,
    model_checks,
    model_sample,
)
from literate.core.models import PaperRecord
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.model_check import check_model
from tests.stages.test_filter import HUMAN, _output, _to_filter

PAPERS = tuple(
    PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}", abstract="We evaluate LLMs.")
    for n in range(30)
)
INCLUDED = [f"p-{n:02d}" for n in range(6)]
EXCLUDED = [f"p-{n:02d}" for n in range(6, 12)]
WRONG = {"p-06", "p-07"}  # the model includes these two the person excluded


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``filter`` with 30 papers; the person included 6 and excluded 6."""
    flow = ProjectFlow.create(tmp_path, "mc", "Model check", "scoping")
    _to_filter(flow, start=False, papers=PAPERS)
    _decide(flow, INCLUDED, "include")
    _decide(flow, EXCLUDED, "exclude")
    return flow


def _decide(flow: ProjectFlow, papers: list[str], decision: str) -> None:
    flow.decide([(p, decision, "I1", "a person's decision") for p in papers], by=HUMAN)


def _model(flow: ProjectFlow, budget: float = 5.0) -> tuple[FakeRuntime, CostTracker]:
    tracker = CostTracker(flow.store, budget_usd=budget)

    def script(messages: list[Any]) -> FakeTurn:
        paper = messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0]
        if paper in INCLUDED or paper in WRONG:
            return FakeTurn.final(_output())
        return FakeTurn.final(_output(e1="met"))

    return FakeRuntime(script, tracker, model="fake-2"), tracker


def test_a_check_records_one_event_with_hand_computed_agreement_and_kappa(
    flow: ProjectFlow,
) -> None:
    decisions_before = flow.store.read("decisions")
    position = (flow.machine.current_checkpoint, flow.machine.status)
    runtime, tracker = _model(flow)
    check = check_model(flow, runtime, tracker, by=HUMAN, model="fake-2", size=12)
    # 12 pairs, 10 agree; model 8 include / 4 exclude, person 6 / 6:
    # pe = (8*6 + 4*6) / 144 = 0.5, kappa = (10/12 - 0.5) / 0.5 = 2/3
    assert check.n == 12 and sorted(check.papers) == sorted(INCLUDED + EXCLUDED)
    assert check.agreement == pytest.approx(10 / 12)
    assert check.kappa == pytest.approx(2 / 3)
    assert {(d.paper_id, d.person, d.model) for d in check.disagreements} == {
        ("p-06", "exclude", "include"),
        ("p-07", "exclude", "include"),
    }
    assert check.disagreements[0].title.startswith("Paper ")
    assert (check.model, check.runtime, check.by) == ("fake-2", "fake", HUMAN)
    assert check.cost_usd > 0 and check.stopped is None
    # no decision, no transition; one event; the runs are the check agent's, not the filter's
    assert flow.store.read("decisions") == decisions_before
    assert (flow.machine.current_checkpoint, flow.machine.status) == position
    events = flow.store.read("events")
    assert [e.stage for e in events if e.kind == MODEL_CHECKED] == ["filter"]
    runs = [e for e in events if e.kind == "agent.run"]
    assert len(runs) == 12 and {(e.by, e.stage) for e in runs} == {(MODEL_CHECK_AGENT, "filter")}
    assert tokens_per_item(flow.store, RUNS["filter"]) is None  # the filter's history is clean
    (latest,) = model_checks(flow.store)
    assert latest.kappa == check.kappa and latest.time is not None


def test_the_sample_is_seeded_balanced_and_only_decided_papers(flow: ProjectFlow) -> None:
    _decide(flow, ["p-20"], "unsure")  # not a decision to agree with
    first = model_sample(flow.store, 8, seed=3)
    assert first == model_sample(flow.store, 8, seed=3)
    assert len(first) == 8 and set(first) <= set(INCLUDED + EXCLUDED)
    assert len(set(first) & set(INCLUDED)) == 4  # half and half
    others = {tuple(model_sample(flow.store, 8, seed=s)) for s in range(6)}
    assert len(others) > 1
    # more than one side has: the rest comes from the other side
    _decide(flow, [f"p-{n:02d}" for n in range(12, 20)], "exclude")
    lopsided = model_sample(flow.store, 16, seed=0)
    assert len(lopsided) == 16 and set(INCLUDED) <= set(lopsided)
    assert "p-20" not in model_sample(flow.store, 50)


def test_too_few_decided_papers_or_a_bad_size_is_refused(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "few", "Few", "scoping")
    _to_filter(flow, start=False, papers=PAPERS)
    _decide(flow, INCLUDED, "include")
    runtime, tracker = _model(flow)
    with pytest.raises(ModelCheckError, match="at least 10"):
        check_model(flow, runtime, tracker, by=HUMAN)
    assert runtime.tasks == [] and model_checks(flow.store) == []
    assert check_size(flow.store) == 0  # refused, so the estimate counts nothing
    with pytest.raises(ModelCheckError, match="1 to 50"):
        model_sample(flow.store, 51)


def test_a_project_with_no_adopted_protocol_is_refused(flow: ProjectFlow) -> None:
    flow.store.update_meta(protocol_version=0)
    runtime, tracker = _model(flow)
    with pytest.raises(ModelCheckError, match="adopted protocol"):
        check_model(flow, runtime, tracker, by=HUMAN, size=12)
    assert runtime.tasks == [] and model_checks(flow.store) == []


def test_a_budget_stop_after_a_few_papers_keeps_only_those_done(flow: ProjectFlow) -> None:
    """The fourth paper's call finds the spending past the budget: the check ends there, with
    the three papers done in ``papers`` and n and agreement over them alone."""
    tracker = CostTracker(flow.store, budget_usd=1.0)
    calls: list[str] = []

    def script(messages: list[Any]) -> FakeTurn:
        paper = messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0]
        calls.append(paper)
        if len(calls) == 4:  # before the 4th call is made, something spends the budget
            tracker.record(
                runtime="fake",
                model="fake-2",
                tokens_in=0,
                tokens_out=0,
                stage="filter",
                prompt_hash="x",
                reported_usd=2.0,
            )
        include = paper in INCLUDED or paper in WRONG
        return FakeTurn.final(_output() if include else _output(e1="met"))

    runtime = FakeRuntime(script, tracker, model="fake-2")
    check = check_model(flow, runtime, tracker, by=HUMAN, model="fake-2", size=12)
    assert check.stopped == "budget" and len(calls) == 4 and check.papers == tuple(calls[:3])
    assert check.papers == tuple(model_sample(flow.store, 12)[:3])
    assert check.n == 3 and check.not_judged == ()
    wrong = sum(1 for p in check.papers if p in WRONG)
    assert check.agreement == pytest.approx((3 - wrong) / 3)
    assert len(check.disagreements) == wrong
    (event,) = [e for e in flow.store.read("events") if e.kind == MODEL_CHECKED]
    assert event.data["stopped"] == "budget" and event.data["papers"] == calls[:3]
    assert event.data["n"] == 3 and checked_papers(flow.store) == 3


def test_check_size_is_the_requested_size_up_to_the_decided_papers(flow: ProjectFlow) -> None:
    assert check_size(flow.store) == 12  # 20 asked, 12 decided
    assert check_size(flow.store, 5) == 5


def test_papers_the_model_cannot_judge_are_listed_and_left_out_of_the_measures(
    flow: ProjectFlow,
) -> None:
    """p-00 gets invalid output twice and p-06 a runtime that raises twice: both are paid for,
    so they are in ``papers`` and the estimate's count, but not in n, agreement or kappa."""
    tracker = CostTracker(flow.store, budget_usd=5.0)

    def script(messages: list[Any]) -> FakeTurn:
        paper = messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0]
        if paper == "p-00":
            return FakeTurn.final({"checks": [], "reason": "x"})
        if paper == "p-06":
            raise RuntimeError("the model server went away")
        include = paper in INCLUDED or paper in WRONG
        return FakeTurn.final(_output() if include else _output(e1="met"))

    runtime = FakeRuntime(script, tracker, model="fake-2")
    check = check_model(flow, runtime, tracker, by=HUMAN, model="fake-2", size=12)
    assert set(check.not_judged) == {"p-00", "p-06"}
    assert len(check.papers) == 12 and checked_papers(flow.store) == 12
    # 10 pairs, 9 agree (p-07 wrong); model 6 include / 4 exclude, person 5 / 5:
    # pe = (6*5 + 4*5) / 100 = 0.5, kappa = (0.9 - 0.5) / 0.5 = 0.8
    assert check.n == 10 and check.agreement == pytest.approx(0.9)
    assert check.kappa == pytest.approx(0.8)
    assert [d.paper_id for d in check.disagreements] == ["p-07"]


def test_a_runtime_that_always_raises_records_no_model_name(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=5.0)

    def script(messages: list[Any]) -> FakeTurn:
        raise RuntimeError("down")

    check = check_model(flow, FakeRuntime(script, tracker), tracker, by=HUMAN, size=10)
    assert check.model is None and check.n == 0 and len(check.not_judged) == 10
    assert check.agreement is None and check.kappa is None


def test_the_adopted_guide_is_in_the_candidates_prompt_and_recorded(flow: ProjectFlow) -> None:
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    runtime, tracker = _model(flow)
    check = check_model(flow, runtime, tracker, by=HUMAN, size=10)
    assert "Surveys are out." in runtime.tasks[0].messages[0].content
    assert check.guide_version == 1 and model_checks(flow.store)[0].guide_version == 1


def test_the_budget_stops_a_check_and_the_estimate_prices_it(flow: ProjectFlow) -> None:
    runtime, tracker = _model(flow, budget=0.0)
    check = check_model(flow, runtime, tracker, by=HUMAN, size=12)
    assert check.stopped == "budget" and check.n == 0 and runtime.tasks == []
    estimate = estimate_run(
        flow.store, "screening.model_check", tracker, runtime="openai", model="gpt-4o-mini"
    )
    assert (estimate.items, estimate.unit, estimate.checkpoint) == (12, "paper", "filter")
    assert estimate.source == "defaults" and estimate.fits == "no"  # no budget left
    sized = estimate_run(
        flow.store, "screening.model_check", tracker, runtime="openai", model="gpt-4o", size=10
    )
    assert sized.items == 10  # the size asked, not the default's
    with pytest.raises(ValueError, match="does not take a size"):
        estimate_run(flow.store, "filter", tracker, runtime="openai", model="gpt-4o", size=10)
    runtime, tracker = _model(flow)
    check_model(flow, runtime, tracker, by=HUMAN, size=12)
    later = estimate_run(
        flow.store, "screening.model_check", tracker, runtime="openai", model="gpt-4o-mini"
    )
    assert later.source == "history" and later.history_runs == 12
