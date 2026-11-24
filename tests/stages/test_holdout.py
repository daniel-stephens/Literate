"""The blind check of 10 papers before the agent screens alone (H3-6a, #365)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.calibration import calibration_sample
from literate.core.flow import ProjectFlow
from literate.core.holdout import (
    HOLDOUT_SIZE,
    KAPPA_THRESHOLD,
    accept_check,
    check_state,
    checks,
)
from literate.core.learning import HOLDOUT_DONE, learning_target
from literate.core.machine import TransitionError
from literate.export.checklist import prisma_scr_checklist
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.filter import run_filter
from literate.stages.learning import check_round, start_next_round
from tests.stages.test_filter import HUMAN, PAPERS, _output, _to_filter
from tests.stages.test_learning import MORE, _seeded

pytestmark = pytest.mark.blind_check


def _excluded_by_agent(paper: str) -> bool:
    """The fake agent excludes papers whose number is odd, so both decisions occur."""
    tail = paper.rsplit("-", 1)[-1]
    return tail.isdigit() and int(tail) % 2 == 1


def _agent(flow: ProjectFlow) -> tuple[FakeRuntime, CostTracker]:
    tracker = CostTracker(flow.store, budget_usd=5.0)

    def script(messages: list[Any]) -> FakeTurn:
        paper = messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0]
        return FakeTurn.final(_output(i1="not_met" if _excluded_by_agent(paper) else "met"))

    return FakeRuntime(script, tracker, model="fake-1"), tracker


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    """At ``filter`` with 50 papers and the 20 calibration papers labelled the classic way."""
    flow = ProjectFlow.create(tmp_path, "chk", "Check", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    _label_as_agent(flow, _seeded(flow)[:20])
    return flow


def _label_as_agent(flow: ProjectFlow, papers: list[str], agree: bool = True) -> None:
    rows = []
    for paper in papers:
        excluded = _excluded_by_agent(paper) == agree
        rows.append((paper, "exclude" if excluded else "include", "I1", "a person's label"))
    flow.decide(rows, by=HUMAN)


def _check_papers(flow: ProjectFlow) -> list[str]:
    return list(check_state(flow.store, calibration_sample(flow.store)).papers)


def test_the_check_papers_are_ten_seeded_papers_outside_the_sample(flow: ProjectFlow) -> None:
    papers = _check_papers(flow)
    assert len(papers) == HOLDOUT_SIZE and not set(papers) & set(calibration_sample(flow.store))
    assert papers == _check_papers(flow)  # seeded: the same every time


def test_screening_waits_for_the_blind_labels(flow: ProjectFlow) -> None:
    outcome = run_filter(flow, *_agent(flow))
    assert not outcome.ok and outcome.stop_reason == "needs_labels"
    assert "label the 10 blind check papers" in (outcome.reason or "")
    assert set(outcome.missing) == set(_check_papers(flow))
    assert not [e for e in flow.store.read("events") if e.kind == "agent.run"]


def test_a_passed_check_lets_the_agent_screen_the_rest(flow: ProjectFlow) -> None:
    papers = _check_papers(flow)
    _label_as_agent(flow, papers)
    runtime, tracker = _agent(flow)
    outcome = run_filter(flow, runtime, tracker)
    assert outcome.ok and outcome.stop_reason == "completed" and outcome.screened == 50
    (done,) = checks(flow.store)
    assert done.passed and done.kappa == pytest.approx(1.0) and done.n == HOLDOUT_SIZE
    text = " ".join(i.recorded for i in prisma_scr_checklist(flow.store).items)
    assert "Cohen's kappa 1.00, at or above 0.7, so the agent screened the rest." in text
    screened = [
        t.messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0] for t in runtime.tasks
    ]
    assert set(screened[:30]) == set(calibration_sample(flow.store)) | set(papers)


def test_a_failed_check_stops_before_the_rest(flow: ProjectFlow) -> None:
    papers = _check_papers(flow)
    _label_as_agent(flow, papers, agree=False)
    runtime, tracker = _agent(flow)
    outcome = run_filter(flow, runtime, tracker)
    assert not outcome.ok and outcome.stop_reason == "below_threshold"
    assert f"is below {KAPPA_THRESHOLD}" in (outcome.reason or "")
    assert "another learning round" in (outcome.reason or "") and "go ahead with a reason" in (
        outcome.reason or ""
    )
    assert len(runtime.tasks) == 30  # the sample and the check papers, not the rest
    assert flow.machine.status == "failed"
    again = run_filter(flow, *_agent(flow))
    assert again.stop_reason == "below_threshold"
    assert len([e for e in flow.store.read("events") if e.kind == HOLDOUT_DONE]) == 1


def test_going_ahead_with_a_reason_screens_the_rest_and_is_reported(flow: ProjectFlow) -> None:
    _label_as_agent(flow, _check_papers(flow), agree=False)
    run_filter(flow, *_agent(flow))
    accepted = accept_check(flow.store, "  the check papers were all borderline  ", by=HUMAN)
    assert accepted.accepted == "the check papers were all borderline"
    outcome = run_filter(flow, *_agent(flow))
    assert outcome.ok and outcome.stop_reason == "completed"
    text = " ".join(i.recorded for i in prisma_scr_checklist(flow.store).items)
    assert "the reviewers went ahead with the agent: the check papers were all borderline." in text


def test_another_round_then_a_fresh_check(flow: ProjectFlow) -> None:
    first = _check_papers(flow)
    _label_as_agent(flow, first, agree=False)
    run_filter(flow, *_agent(flow))
    assert learning_target(flow.store) == 25
    check_round(flow)  # allowed again after a failed check, even for a classic calibration
    outcome = start_next_round(flow, *_agent(flow))
    assert outcome.ok and len(outcome.picked) == 5
    _label_as_agent(flow, list(outcome.picked))
    sample = calibration_sample(flow.store)
    assert len(sample) == 25
    fresh = _check_papers(flow)
    assert len(fresh) == HOLDOUT_SIZE and not set(fresh) & (set(first) | set(sample))
    waiting = run_filter(flow, *_agent(flow))
    assert waiting.stop_reason == "needs_labels" and "blind check papers" in (waiting.reason or "")
    _label_as_agent(flow, fresh)
    assert run_filter(flow, *_agent(flow)).ok
    assert [c.passed for c in checks(flow.store)] == [False, True]


def test_an_undefined_kappa_does_not_pass(flow: ProjectFlow) -> None:
    papers = _check_papers(flow)
    flow.decide([(p, "include", "I1", "fits") for p in papers], by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker)  # the agent includes everything
    outcome = run_filter(flow, runtime, tracker)
    assert outcome.stop_reason == "below_threshold" and "kappa undefined" in (outcome.reason or "")


def test_with_no_paper_left_there_is_no_check(tmp_path: Path) -> None:
    small = ProjectFlow.create(tmp_path, "sm", "Small", "scoping")
    _to_filter(small, start=False)  # 2 papers, both in the sample
    _label_as_agent(small, small.store.list_papers())
    assert check_state(small.store, calibration_sample(small.store)).status == "none"
    assert run_filter(small, *_agent(small)).ok


def test_going_ahead_is_refused_without_a_failed_check(flow: ProjectFlow) -> None:
    with pytest.raises(TransitionError, match="no failed blind check"):
        accept_check(flow.store, "why not", by=HUMAN)
    _label_as_agent(flow, _check_papers(flow), agree=False)
    run_filter(flow, *_agent(flow))
    with pytest.raises(ValueError, match="say why"):
        accept_check(flow.store, "   ", by=HUMAN)
    accept_check(flow.store, "borderline set", by=HUMAN)
    with pytest.raises(TransitionError, match="no failed blind check"):
        accept_check(flow.store, "again", by=HUMAN)


# ---- review round 1 (R1-1 to R1-6) -----------------------------------------------------------


def test_no_check_is_named_while_rounds_are_under_way(tmp_path: Path) -> None:
    from literate.core.holdout import pending_check
    from literate.core.views import checkpoint_view as show
    from literate.stages.learning import start_next_round as next_round

    flow = ProjectFlow.create(tmp_path, "rnd", "Rounds", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    _label_as_agent(flow, _seeded(flow)[:5])
    outcome = next_round(flow, *_agent(flow))
    _label_as_agent(flow, list(outcome.picked))  # 10 of 20 labelled: rounds still under way
    assert pending_check(flow.store) == ()
    view = show(flow.store, "filter")
    assert "check" not in view.facts


def test_the_guide_agent_never_learns_from_a_pending_check(flow: ProjectFlow) -> None:
    from literate.stages.guide_agent import check_draft

    papers = _check_papers(flow)
    _label_as_agent(flow, papers)  # labelled, but the check has not run yet
    _, _, decided = check_draft(flow)
    assert not set(decided) & set(papers) and len(decided) == 20
    run_filter(flow, *_agent(flow))  # the check is recorded: its labels may now teach the guide
    _, _, decided = check_draft(flow)
    assert set(papers) <= set(decided)


def test_a_library_of_sample_and_check_alone_records_the_check(tmp_path: Path) -> None:
    exact = ProjectFlow.create(tmp_path, "ex", "Exact", "scoping")
    _to_filter(exact, start=False, papers=PAPERS + MORE[:28])  # 30 papers: 20 + 10
    _label_as_agent(exact, _seeded(exact)[:20])
    _label_as_agent(exact, _check_papers(exact))
    outcome = run_filter(exact, *_agent(exact), max_papers=30)
    assert outcome.ok and [c.passed for c in checks(exact.store)] == [True]


def test_show_hides_the_agents_verdict_on_an_unlabelled_check_paper(flow: ProjectFlow) -> None:
    from literate.core.views import checkpoint_view as show

    papers = _check_papers(flow)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    flow.start_drafting("filter", by="filter-agent")
    from literate.stages.filter import screen_paper

    screen_paper(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker, papers[0])
    view = show(flow.store, "filter")
    shown = {d["paper_id"] for d in view.facts["decisions"]}
    assert papers[0] not in shown and view.facts["hidden"] == [papers[0]]
    _label_as_agent(flow, [papers[0]])
    view = show(flow.store, "filter")
    assert papers[0] in {d["paper_id"] for d in view.facts["decisions"]}


# ---- review round 2 (R2-1 to R2-3) -----------------------------------------------------------


def _prescreen(flow: ProjectFlow) -> None:
    """The agent screened the library in an earlier run, before any check (as Corpus Generation)."""
    from literate.stages.filter import screen_paper

    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker)
    flow.start_drafting("filter", by="filter-agent")
    for paper in flow.store.list_papers():
        screen_paper(flow, runtime, tracker, paper)


def test_confirming_never_labels_a_blind_check_paper(flow: ProjectFlow) -> None:
    from literate.core.decisions import DecisionError, latest_human_decisions

    _prescreen(flow)
    papers = _check_papers(flow)
    records, _ = flow.confirm(None, by=HUMAN)  # "confirm all"
    assert records and not {r.paper_id for r in records} & set(papers)
    assert not set(papers) & set(latest_human_decisions(flow.store))
    with pytest.raises(DecisionError, match="is a blind check paper: decide it yourself"):
        flow.confirm([papers[0]], by=HUMAN)


def test_check_papers_screened_under_another_guide_are_screened_again(flow: ProjectFlow) -> None:
    from literate.core.guide import write_guide

    _prescreen(flow)  # no guide then
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    papers = _check_papers(flow)
    _label_as_agent(flow, papers)
    runtime, tracker = _agent(flow)
    run_filter(flow, runtime, tracker)
    screened = {
        t.messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0] for t in runtime.tasks
    }
    assert set(papers) <= screened  # re-screened with guide v1, unlike the sample
    assert all("Surveys are out." in t.messages[0].content for t in runtime.tasks)


def test_a_send_back_voids_a_check(flow: ProjectFlow) -> None:
    _label_as_agent(flow, _check_papers(flow))
    assert run_filter(flow, *_agent(flow)).ok
    assert [c.passed for c in checks(flow.store)] == [True]
    flow.send_back("filter", "look again at E1", by=HUMAN)
    assert checks(flow.store) == []
    assert check_state(flow.store, calibration_sample(flow.store)).status == "pending"


# ---- tech debt from PR #366 (#367) ------------------------------------------------------------


def test_a_capped_run_does_not_record_a_check_on_stale_verdicts(flow: ProjectFlow) -> None:
    from literate.core.guide import write_guide

    _prescreen(flow)  # every paper has a verdict made under no guide
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    _label_as_agent(flow, _check_papers(flow))
    outcome = run_filter(flow, *_agent(flow), max_papers=3)  # 3 of the 10 check papers re-screened
    assert not outcome.ok and outcome.stop_reason == "unscreened"
    assert "blind check papers are not yet screened with the guide in force" in (
        outcome.reason or ""
    )
    assert checks(flow.store) == []
    assert not [e for e in flow.store.read("events") if e.kind == HOLDOUT_DONE]
    resumed = run_filter(
        flow, *_agent(flow)
    )  # the next run screens the rest of them, then measures
    assert resumed.ok
    (done,) = checks(flow.store)
    assert done.n == HOLDOUT_SIZE


def test_a_check_paper_whose_rescreen_fails_holds_the_check(flow: ProjectFlow) -> None:
    from literate.core.guide import write_guide

    _prescreen(flow)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    papers = _check_papers(flow)
    _label_as_agent(flow, papers)
    tracker = CostTracker(flow.store, budget_usd=5.0)

    def script(messages: list[Any]) -> FakeTurn:
        if f"Paper id: {papers[0]}\n" in messages[0].content:
            return FakeTurn.failure("HTTP 500")  # a runtime error: no new decision
        return FakeTurn.final(_output())

    outcome = run_filter(flow, FakeRuntime(script, tracker), tracker)
    assert not outcome.ok and outcome.stop_reason == "unscreened"
    assert papers[0] in (outcome.reason or "")
    assert checks(flow.store) == [] and flow.machine.status == "failed"


def test_a_send_back_also_voids_a_failed_checks_extra_round(flow: ProjectFlow) -> None:
    from literate.core.learning import failed_checks

    _label_as_agent(flow, _check_papers(flow), agree=False)
    run_filter(flow, *_agent(flow))
    assert failed_checks(flow.store) == 1 and learning_target(flow.store) == 25
    accept_check(flow.store, "borderline papers", by=HUMAN)
    assert run_filter(flow, *_agent(flow)).ok  # screened and submitted: now it can be sent back
    flow.send_back("filter", "look again at E1", by=HUMAN)
    assert failed_checks(flow.store) == 0 and learning_target(flow.store) == 20
    with pytest.raises(TransitionError, match="already labelled"):
        check_round(flow)  # a classic calibration again: no extra round is owed
