"""The review and appraisal gates read their lists from one function each (#966), so the
progress route (#965) can show the same lists the gates refuse on."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core import answers
from literate.core.answers import review_calibration_sample, review_open
from literate.core.appraisal import appraisal_gate, appraisal_open
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeTurn
from tests.stages import test_appraisal, test_review
from tests.stages import test_review_gates as gates
from tests.stages.test_filter import HUMAN


def test_the_review_gate_refuses_on_review_open(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow, blank=False)  # p-long and p-two included
    store = flow.store
    assert review_open(store).unanswered == ("p-long", "p-two")
    tracker = CostTracker(store, budget_usd=5.0)
    outcome, _ = test_review._answer(flow, tracker, FakeTurn.final(test_review._output()))
    assert outcome.ok  # p-long only
    blocked = review_open(store)
    assert blocked.unanswered == ("p-two",) and blocked.calibration == ("p-two", "p-long")
    # p-two waits for the agent, not for a person (review of #967, R1-3)
    assert blocked.papers_to_check() == ["p-long"]
    outcome, _ = test_review._answer(
        flow, tracker, FakeTurn.final(test_review._output()), paper="p-two"
    )
    assert outcome.ok
    blocked = review_open(store)
    assert blocked.unanswered == () and blocked.calibration == ("p-long", "p-two")
    assert blocked.papers_to_check() == ["p-long", "p-two"]
    flow.machine.submit("review", by="review-agent")
    with pytest.raises(TransitionError, match=r"calibration is incomplete \(p-long, p-two"):
        flow.approve("review", by=HUMAN)


def test_the_appraisal_gate_refuses_on_appraisal_open(tmp_path: Path) -> None:
    flow = test_appraisal.at_appraisal(tmp_path)  # s1 (reports a and b) and c
    store = flow.store
    blocked = appraisal_open(store)
    assert len(blocked.included) == 2 and blocked.appraised == ()
    assert set(blocked.textless + blocked.waiting) == set(blocked.included)
    assert blocked.studies_to_confirm() == []
    assert appraisal_gate(store, HUMAN) == "2 included studies are not appraised (s1, c)"
    outcome, _ = test_appraisal._run(flow)
    assert outcome.ok
    blocked = appraisal_open(store)
    assert blocked.appraised == blocked.included
    assert blocked.studies_to_confirm() == ["s1", "c"]  # the agent's judgements wait
    refusal = appraisal_gate(store, HUMAN)
    first = ", ".join(f"{study} {item}" for study, item in blocked.open_items[:5])
    assert refusal == (
        f"{len(blocked.open_items)} judgements are not confirmed or overridden by a person "
        f"({first}, …)"
    )


def test_an_empty_calibration_sample_still_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #967, R1-1: with no review paper's text left, the sample is empty and the
    calibration incomplete with nothing listed; the gate still refuses."""
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    for paper in ("p-long", "p-two"):
        test_review._answer(flow, tracker, FakeTurn.final(test_review._output()), paper=paper)
    report = answers.review_calibration_report(flow.store, test_review.PROTOCOL)
    empty = report.model_copy(update={"sample": (), "unanswered": (), "unchecked": ()})
    monkeypatch.setattr(answers, "review_calibration_report", lambda *_: empty)
    blocked = review_open(flow.store)
    assert blocked.calibration_incomplete and blocked.calibration == ()
    flow.machine.submit("review", by="review-agent")
    with pytest.raises(TransitionError, match="calibration is incomplete"):
        flow.approve("review", by=HUMAN)


def test_answers_due_are_the_gates_list(tmp_path: Path) -> None:
    probe = gates._flow(tmp_path / "probe")
    sample = review_calibration_sample(probe.store)
    rest = [p for p in probe.store.list_papers() if p not in sample]
    flow = gates._all_answered(tmp_path / "flow", {rest[0]: gates._output(Q1=gates.MADE_UP)})
    blocked = review_open(flow.store)
    assert not blocked.calibration_incomplete and blocked.due == ((rest[0], "Q1"),)
    assert blocked.papers_to_check() == [rest[0]]
    with pytest.raises(TransitionError, match=rf"1 answer need a person's check \({rest[0]} Q1\)"):
        flow.approve("review", by=HUMAN)


def test_an_unanswered_paper_is_the_gates_first_list(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    test_review._to_review(flow, blank=False)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    test_review._answer(flow, tracker, FakeTurn.final(test_review._output()))  # p-long only
    assert review_open(flow.store).unanswered == ("p-two",)
    flow.machine.submit("review", by="review-agent")
    with pytest.raises(
        TransitionError, match=r"1 paper without an answer to every question \(p-two\)"
    ):
        flow.approve("review", by=HUMAN)
