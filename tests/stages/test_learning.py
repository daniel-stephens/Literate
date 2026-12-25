"""Active learning rounds of 5 papers (H3-5a, #359)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.calibration import calibration_sample, seeded_order
from literate.core.flow import ProjectFlow
from literate.core.guide import write_guide
from literate.core.learning import (
    LEARNING_ROUND,
    POOL_SIZE,
    ROUND_SIZE,
    PoolVerdict,
    learning_needs,
    learning_rounds,
    least_sure,
    round_disagreements,
)
from literate.core.machine import TransitionError
from literate.core.models import PaperRecord
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.filter import run_filter
from literate.stages.learning import check_round, start_next_round
from tests.stages.test_filter import HUMAN, PAPERS, _output, _to_filter

MORE = tuple(
    PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}", abstract="We evaluate LLMs.")
    for n in range(48)
)
UNSURE = {"p-03", "p-17"}  # the agent says unsure on these
LOW = {"p-08": 0.2, "p-21": 0.3, "p-30": 0.4}  # and is barely sure on these


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``filter`` with 50 papers, nothing labelled."""
    flow = ProjectFlow.create(tmp_path, "lrn", "Learning", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    return flow


def _label(flow: ProjectFlow, papers: list[str], decision: str = "include") -> None:
    rows = [(p, decision, "I1", "a person's label") for p in papers]
    flow.decide(rows, by=HUMAN)


def _agent(flow: ProjectFlow, budget: float = 5.0) -> tuple[FakeRuntime, CostTracker]:
    tracker = CostTracker(flow.store, budget_usd=budget)

    def script(messages: list[Any]) -> FakeTurn:
        first = messages[0].content
        paper = first.split("Paper id: ", 1)[1].split("\n", 1)[0]
        if paper in UNSURE:
            return FakeTurn.final(_output(i1="unclear", confidence=0.5))
        return FakeTurn.final(_output(confidence=LOW.get(paper, 0.9)))

    return FakeRuntime(script, tracker, model="fake-1"), tracker


def _seeded(flow: ProjectFlow) -> list[str]:
    return seeded_order(f"{flow.store.slug}:protocol-v1", flow.store.list_papers())


# ---- the core: choosing and the sample ---------------------------------------------------------


def test_least_sure_puts_unjudged_then_unsure_then_low_confidence_first() -> None:
    pool = [
        PoolVerdict(paper_id="a", decision="include", confidence=0.9),
        PoolVerdict(paper_id="b", decision="exclude", confidence=0.3),
        PoolVerdict(paper_id="c", decision="unsure", confidence=0.8),
        PoolVerdict(paper_id="d", decision=None),
        PoolVerdict(paper_id="e", decision="include", confidence=0.3),
    ]
    assert least_sure(pool, 4) == ["d", "c", "b", "e"]  # ties keep the pool's order
    assert least_sure(pool, 0) == []


def test_without_rounds_the_sample_is_the_seeded_one(flow: ProjectFlow) -> None:
    assert calibration_sample(flow.store) == _seeded(flow)[:20]
    assert learning_needs(flow.store, calibration_sample(flow.store)) is None


# ---- a round -----------------------------------------------------------------------------------


def test_a_round_tries_a_pool_as_a_trial_and_picks_the_least_sure(flow: ProjectFlow) -> None:
    first = _seeded(flow)[:ROUND_SIZE]
    _label(flow, first)
    runtime, tracker = _agent(flow)
    outcome = start_next_round(flow, runtime, tracker)
    assert outcome.ok and outcome.round == 2 and outcome.tried == POOL_SIZE
    pool = [
        t.messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0] for t in runtime.tasks
    ]
    assert not set(pool) & set(first)  # labelled papers are not tried again
    expected = [p for p in pool if p in UNSURE] + sorted(
        (p for p in pool if p in LOW), key=lambda p: LOW[p]
    )
    assert list(outcome.picked) == (expected + [p for p in pool if p not in expected])[:ROUND_SIZE]
    assert flow.store.read("decisions") == [
        d for d in flow.store.read("decisions") if d.by == HUMAN
    ]
    (event,) = [e for e in flow.store.read("events") if e.kind == LEARNING_ROUND]
    assert event.data["round"] == 2 and event.data["picked"] == list(outcome.picked)
    assert len(event.data["pool"]) == POOL_SIZE
    assert calibration_sample(flow.store) == first + list(outcome.picked)
    assert all(c.stage == "filter" for c in flow.store.read("costs"))


def test_the_pool_is_screened_with_the_guide_in_force(flow: ProjectFlow) -> None:
    first = _seeded(flow)[:ROUND_SIZE]
    _label(flow, first)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    runtime, tracker = _agent(flow)
    start_next_round(flow, runtime, tracker)
    assert "Surveys are out." in runtime.tasks[0].messages[0].content
    assert learning_rounds(flow.store)[0].guide_version == 1


def test_screening_waits_while_rounds_are_under_way(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    runtime, tracker = _agent(flow)
    outcome = start_next_round(flow, runtime, tracker)
    _label(flow, list(outcome.picked))
    screening = run_filter(flow, *_agent(flow))
    assert not screening.ok and screening.stop_reason == "needs_labels"
    assert "learning rounds: 10 of 20 calibration papers chosen" in (screening.reason or "")


def test_rounds_fill_the_sample_then_stop(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    for round_number in (2, 3, 4):
        runtime, tracker = _agent(flow)
        outcome = start_next_round(flow, runtime, tracker)
        assert outcome.round == round_number
        _label(flow, list(outcome.picked))
    sample = calibration_sample(flow.store)
    assert len(sample) == 20 and len(set(sample)) == 20
    assert learning_needs(flow.store, sample) is None
    with pytest.raises(TransitionError, match="the learning sample is full"):
        check_round(flow)


def test_disagreements_are_the_labels_that_differ_from_the_pool(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    outcome = start_next_round(flow, *_agent(flow))
    picked = list(outcome.picked)
    unsure_pick = next(p for p in picked if p in UNSURE)
    _label(flow, [unsure_pick], decision="exclude")
    _label(flow, [p for p in picked if p != unsure_pick], decision="include")
    found = round_disagreements(flow.store)
    assert [(d.paper_id, d.round, d.agent, d.human) for d in found] == [
        (unsure_pick, 2, "unsure", "exclude")
    ]
    assert found[0].reason == "a person's label"


def test_a_budget_stop_picks_from_the_papers_tried(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    tracker = CostTracker(flow.store, budget_usd=0.0446)  # one fake gpt-4o call, then refused
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker, model="gpt-4o")
    outcome = start_next_round(flow, runtime, tracker)
    assert outcome.ok and outcome.tried == 1 and outcome.stopped == "budget"
    assert len(outcome.picked) == 1


def test_no_budget_writes_no_round(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    outcome = start_next_round(flow, *_agent(flow, budget=0.0))
    assert not outcome.ok and outcome.reason and "budget" in outcome.reason
    assert learning_rounds(flow.store) == []


def test_refusals_write_nothing(flow: ProjectFlow, tmp_path: Path) -> None:
    with pytest.raises(TransitionError, match="label the 5 chosen papers first"):
        check_round(flow)
    early = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    with pytest.raises(TransitionError, match="learning rounds run at filter"):
        check_round(early)
    tiny = ProjectFlow.create(tmp_path, "tiny", "Tiny", "scoping")
    _to_filter(tiny, start=False)  # 2 papers: the sample is the whole library
    _label(tiny, tiny.store.list_papers())
    with pytest.raises(TransitionError, match="the 2 calibration papers are already labelled"):
        check_round(tiny)
    assert not [e for e in flow.store.read("events") if e.kind in (LEARNING_ROUND, "agent.run")]


def test_a_calibration_labelled_the_classic_way_is_left_alone(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:20])
    with pytest.raises(TransitionError, match="the 20 calibration papers are already labelled"):
        check_round(flow)
    assert calibration_sample(flow.store) == _seeded(flow)[:20]


def test_labels_given_the_classic_way_still_count(flow: ProjectFlow) -> None:
    seeded = _seeded(flow)
    early = seeded[:5] + seeded[7:14]  # 12 of the 20 labelled before any round
    _label(flow, early)
    outcome = start_next_round(flow, *_agent(flow))
    assert outcome.ok
    sample = calibration_sample(flow.store)
    assert sample[:12] == [p for p in seeded[:20] if p in set(early)]
    assert sample[12:] == list(outcome.picked) and len(sample) == 17
    (event,) = [e for e in flow.store.read("events") if e.kind == LEARNING_ROUND]
    assert event.data["round_one"] == sample[:12]


def test_a_runtime_error_writes_no_round(flow: ProjectFlow) -> None:
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.failure("connection reset")], tracker)
    outcome = start_next_round(flow, runtime, tracker)
    assert not outcome.ok and outcome.stopped == "error"
    assert outcome.reason and "connection reset" in outcome.reason
    assert learning_rounds(flow.store) == []


def test_papers_the_agent_could_not_judge_are_the_least_sure(flow: ProjectFlow) -> None:
    """A failure that belongs to the paper (its output, not the runtime) makes it least sure."""
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final({"checks": [], "reason": "x"})] * 20, tracker)
    outcome = start_next_round(flow, runtime, tracker)
    assert outcome.ok and len(outcome.picked) == ROUND_SIZE
    (item,) = learning_rounds(flow.store)
    assert all(v.decision is None for v in item.pool)


def test_with_nothing_left_to_choose_screening_goes_ahead(tmp_path: Path) -> None:
    small = ProjectFlow.create(tmp_path, "small", "Small", "scoping")
    _to_filter(small, start=False, papers=PAPERS + MORE[:10])  # 12 papers
    seeded = _seeded(small)
    _label(small, seeded[:10])  # 10 of the 12 labelled the classic way
    outcome = start_next_round(small, *_agent(small))
    assert outcome.ok and len(outcome.picked) == 2
    with pytest.raises(TransitionError, match="label the 2 chosen papers first"):
        check_round(small)
    _label(small, list(outcome.picked))
    sample = calibration_sample(small.store)
    assert len(sample) == 12
    assert learning_needs(small.store, sample) is None


def test_every_paper_labelled_or_chosen_leaves_nothing_to_try(tmp_path: Path) -> None:
    small = ProjectFlow.create(tmp_path, "left", "Left", "scoping")
    _to_filter(small, start=False, papers=PAPERS + MORE[:10])  # 12 papers, sample of 12
    seeded = _seeded(small)
    _label(small, seeded[:5])
    _label(small, seeded[5:])  # every paper labelled, the sample (all 12) too
    with pytest.raises(TransitionError, match="already labelled"):
        check_round(small)
    other = ProjectFlow.create(tmp_path, "other", "Other", "scoping")
    _to_filter(other, start=False, papers=PAPERS + MORE[:10])
    seeded = _seeded(other)
    _label(other, seeded[:5])
    outcome = start_next_round(other, *_agent(other))  # picks 5 of the 7 left
    _label(other, list(outcome.picked))
    _label(
        other, [p for p in other.store.list_papers() if p not in calibration_sample(other.store)]
    )
    with pytest.raises(
        TransitionError, match="every paper is labelled or chosen; there is nothing"
    ):
        check_round(other)


# ---- the view the API returns (H3-5b) ---------------------------------------------------------


def test_the_view_shows_progress_and_never_an_unlabelled_verdict(flow: ProjectFlow) -> None:
    from literate.stages.learning import rounds_view

    before = rounds_view(flow)
    assert before.rounds == () and len(before.sample) == ROUND_SIZE and before.labelled == ()
    assert before.classic is False
    assert not before.can_start and "label the 5 chosen papers first" in (before.why_not or "")
    _label(flow, _seeded(flow)[:ROUND_SIZE])
    assert rounds_view(flow).can_start
    outcome = start_next_round(flow, *_agent(flow))
    view = rounds_view(flow)
    assert [(r.round, r.tried, r.picked) for r in view.rounds] == [(2, POOL_SIZE, outcome.picked)]
    assert len(view.sample) == 10 and len(view.labelled) == 5 and view.size == 20
    assert not view.can_start and view.waiting and "10 of 20" in view.waiting
    dumped = view.model_dump_json()  # the picks are unlabelled: no verdict of theirs may show
    assert "unsure" not in dumped and '"confidence"' not in dumped and '"pool"' not in dumped
    assert view.disagreements == ()


def test_the_view_lists_a_labelled_disagreement_and_not_an_agreement(flow: ProjectFlow) -> None:
    from literate.stages.learning import rounds_view

    _label(flow, _seeded(flow)[:ROUND_SIZE])
    outcome = start_next_round(flow, *_agent(flow))
    picked = list(outcome.picked)
    unsure = next(p for p in picked if p in UNSURE)
    agreed = next(p for p in picked if p not in UNSURE)  # the agent said include on it
    _label(flow, [unsure], decision="exclude")
    _label(flow, [agreed], decision="include")
    view = rounds_view(flow)
    assert [(d.paper_id, d.agent, d.human, d.guide_version) for d in view.disagreements] == [
        (unsure, "unsure", "exclude", None)
    ]


def test_the_view_says_when_the_classic_calibration_is_labelled(flow: ProjectFlow) -> None:
    from literate.stages.learning import rounds_view

    _label(flow, _seeded(flow)[:20])
    view = rounds_view(flow)
    assert view.classic is True and not view.can_start
