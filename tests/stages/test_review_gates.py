"""The review begins with a calibration; approval needs failed quotes checked (issue H4-2b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.answers import (
    REVIEW_CALIBRATION_DONE,
    AnswerError,
    answer_checks_due,
    review_calibration_report,
    review_calibration_sample,
    same_answer,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import TransitionError
from literate.core.models import Answer, Decision, PaperRecord
from literate.core.protocol import protocol_to_yaml
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.review import run_review
from tests.stages.test_review import HUMAN, PAGES, PROTOCOL, _output, verify_all

MADE_UP = {**_output()["answers"][0], "quote": "Nothing like this is in the paper at all"}


def _flow(tmp_path: Path, papers: int = 8, review_type: str = "scoping") -> ProjectFlow:
    """At ``review``, not started, with ``papers`` included papers that have text."""
    flow = ProjectFlow.create(tmp_path, "gates", "Gates", review_type)
    machine = flow.machine
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(PROTOCOL))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    ids = [f"p-{n:02d}" for n in range(papers)]
    for paper in ids:
        flow.store.write_paper(PaperRecord(id=paper, title=f"Paper {paper}", source="upload"))
        flow.store.write_pages(paper, PAGES)
    for checkpoint in ("gather.upload", "gather.search", "gather.snowball"):
        machine.start_drafting(checkpoint, by=HUMAN)
        machine.submit(checkpoint, by=HUMAN)
        machine.approve(checkpoint, by=HUMAN)
    flow.decide([(p, "include", "I1", "fits") for p in ids], by=HUMAN)
    flow.submit_manual_filter(by=HUMAN)
    flow.approve("filter", by=HUMAN)
    if "filter.fulltext" in machine.checkpoints:  # a systematic review screens full text too
        for paper in ids:
            flow.store.append(
                "decisions",
                Decision(
                    paper_id=paper,
                    stage="filter.fulltext",
                    decision="include",
                    criterion="I1",
                    reason="fits on full text",
                    confidence=1.0,
                    by=HUMAN,
                    protocol_version=1,
                ),
            )
        machine.start_drafting("filter.fulltext", by=HUMAN)
        machine.submit("filter.fulltext", by=HUMAN)
        machine.approve("filter.fulltext", by=HUMAN)
    return flow


def _run(flow: ProjectFlow, outputs: dict[str, dict[str, Any]] | None = None) -> Any:
    """Run the review; each paper answers ``outputs[paper]`` (default: ``_output()``)."""
    tracker = CostTracker(flow.store, budget_usd=5.0)
    seen: list[str] = []

    def script(messages: list[Any]) -> FakeTurn:
        paper = messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0]
        seen.append(paper)
        return FakeTurn.final((outputs or {}).get(paper, _output()))

    return run_review(flow, FakeRuntime(script, tracker), tracker), seen


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


# ---- the sample and the calibration --------------------------------------------------------------


def test_the_sample_is_a_quarter_of_the_calibration_size_and_seeded(tmp_path: Path) -> None:
    flow = _flow(tmp_path / "a")
    sample = review_calibration_sample(flow.store)
    assert len(sample) == 5 and sample != sorted(sample)
    assert review_calibration_sample(_flow(tmp_path / "b").store) == sample
    assert len(review_calibration_sample(_flow(tmp_path / "c", papers=3).store)) == 3


def test_the_rest_waits_until_a_person_checked_the_sample(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    sample = review_calibration_sample(flow.store)
    outcome, seen = _run(flow)
    assert not outcome.ok and outcome.stop_reason == "needs_verification"
    assert seen == sample and outcome.missing == tuple(sample)
    assert flow.machine.status == "drafting" and _events(flow, "stage.fail") == []
    assert _events(flow, REVIEW_CALIBRATION_DONE) == []
    verify_all(flow)
    outcome, seen = _run(flow)
    assert outcome.ok and set(seen) == {f"p-{n:02d}" for n in range(8)} - set(sample)
    (done,) = _events(flow, REVIEW_CALIBRATION_DONE)
    assert done.data["sample"] == sample and done.data["compared"] == 15
    assert done.data["agreement"] == 1.0 and done.data["protocol_version"] == 1


def test_agreement_counts_corrections(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    sample = review_calibration_sample(flow.store)
    _run(flow)
    flow.answer([(sample[0], "Q1", True, "Something else", "We introduce LongBench", 1)], by=HUMAN)
    flow.answer([(sample[1], "Q3", True, "QA", "We introduce LongBench", 1)], by=HUMAN)
    verify_all(flow)
    report = review_calibration_report(flow.store, PROTOCOL)
    assert report.complete and report.compared == 15
    assert report.agreement == pytest.approx(13 / 15)


@pytest.mark.parametrize(
    ("agent", "person", "same"),
    [
        (("LongBench", True), ("  longbench ", True), True),
        (("yes", True), ("no", True), False),
        (("not reported", False), ("not reported", False), True),
        (("not reported", False), ("QA", True), False),
    ],
)
def test_same_answer(agent: tuple[str, bool], person: tuple[str, bool], same: bool) -> None:
    def make(text: str, found: bool, by: str) -> Answer:
        quote = {"quote": "q", "page": 1} if found else {}
        return Answer(paper_id="p", question_id="Q1", answer=text, found=found, by=by, **quote)

    assert same_answer(make(*agent, "review-agent"), make(*person, HUMAN)) is same


def test_a_small_library_is_all_sample(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=2)
    outcome, _ = _run(flow)
    assert outcome.ok  # nothing waits: the person checks before approving
    with pytest.raises(TransitionError, match="calibration is incomplete"):
        flow.approve("review", by=HUMAN)
    verify_all(flow)
    flow.approve("review", by=HUMAN)
    (done,) = _events(flow, REVIEW_CALIBRATION_DONE)  # noted at the approval
    assert done.data["compared"] == 6 and done.data["agreement"] == 1.0


# ---- checks due and the approval gate ------------------------------------------------------------


def _all_answered(
    tmp_path: Path, outputs: dict[str, dict[str, Any]] | None = None, **kw: Any
) -> ProjectFlow:
    flow = _flow(tmp_path, **kw)
    _run(flow, outputs)
    for paper in review_calibration_sample(flow.store):
        for q in ("Q1", "Q2", "Q3"):
            flow.verify(paper, q, by=HUMAN)
    assert _run(flow, outputs)[0].ok
    return flow


def test_failed_quotes_need_a_person_before_approval(tmp_path: Path) -> None:
    probe = _flow(tmp_path / "probe")
    rest = [p for p in probe.store.list_papers() if p not in review_calibration_sample(probe.store)]
    flow = _all_answered(tmp_path / "flow", {rest[0]: _output(Q1=MADE_UP)})
    assert answer_checks_due(flow.store) == [(rest[0], "Q1")]
    events = len(flow.store.read("events"))
    with pytest.raises(TransitionError, match=rf"1 answer need a person's check \({rest[0]} Q1\)"):
        flow.approve("review", by=HUMAN)
    assert len(flow.store.read("events")) == events
    flow.answer([(rest[0], "Q1", True, "LongBench", "We introduce LongBench", 1)], by=HUMAN)
    assert answer_checks_due(flow.store) == []
    flow.approve("review", by=HUMAN)
    assert flow.machine.current_checkpoint == "synthesis"


def test_a_correction_clears_the_agents_not_found_for_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.machine import AUTO_APPROVE_ENV

    probe = _flow(tmp_path / "probe")
    rest = [p for p in probe.store.list_papers() if p not in review_calibration_sample(probe.store)]
    flow = _all_answered(tmp_path / "flow", {rest[0]: _output(Q1=MADE_UP)})
    flow.answer([(rest[0], "Q1", True, "LongBench", "We introduce LongBench", 1)], by=HUMAN)
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    flow.approve("review", by="auto")
    assert flow.machine.current_checkpoint == "synthesis"


def test_systematic_checks_every_agent_answer(tmp_path: Path) -> None:
    flow = _all_answered(tmp_path, review_type="systematic")
    due = answer_checks_due(flow.store)
    assert len(due) == 9  # the 3 papers outside the sample, 3 questions each
    with pytest.raises(TransitionError, match="9 answers need a person's check"):
        flow.approve("review", by=HUMAN)


def test_approval_refuses_an_unanswered_paper(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=2)
    assert _run(flow)[0].ok
    verify_all(flow)
    flow.store.write_paper(PaperRecord(id="p-late", title="Late", source="upload"))
    late = Decision(
        paper_id="p-late",
        stage="filter",
        decision="include",
        criterion="I1",
        reason="a late inclusion",
        confidence=1.0,
        by=HUMAN,
        protocol_version=1,
    )
    flow.store.append("decisions", late)
    with pytest.raises(TransitionError, match=r"1 paper without an answer to every question"):
        flow.approve("review", by=HUMAN)


# ---- the manual path -----------------------------------------------------------------------------


def test_people_alone_answer_submit_and_approve(tmp_path: Path) -> None:
    flow = _flow(tmp_path, papers=2)
    with pytest.raises(AnswerError, match=r"2 papers of 2 lack a person's answer"):
        flow.submit_manual_review(by=HUMAN)
    rows = [(p, q, False, "", None, None) for p in ("p-00", "p-01") for q in ("Q1", "Q2", "Q3")]
    flow.answer(rows, by=HUMAN)
    summary = flow.submit_manual_review(by=HUMAN)
    assert summary == "review (manual): 2 papers answered by people"
    assert flow.machine.status == "awaiting_review"
    flow.approve("review", by=HUMAN)  # no agent answers: no calibration
    assert flow.machine.current_checkpoint == "synthesis"


def test_manual_review_refusals(tmp_path: Path) -> None:
    from literate.core.decisions import DecisionError

    flow = _flow(tmp_path, papers=1)
    flow.answer([("p-00", q, False, "", None, None) for q in ("Q1", "Q2", "Q3")], by=HUMAN)
    with pytest.raises(DecisionError, match="a person's id"):
        flow.submit_manual_review(by="review-agent")
    flow.submit_manual_review(by=HUMAN)
    with pytest.raises(TransitionError, match="awaiting_review"):
        flow.submit_manual_review(by=HUMAN)


# ---- PR #96 round 1 ------------------------------------------------------------------------------


def test_a_mixed_review_finished_by_people_is_not_stuck(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(lambda messages: FakeTurn.final(_output()), tracker)
    run_review(flow, runtime, tracker, max_papers=1)  # the agent answered one sample paper
    rows = [
        (p, q, False, "", None, None) for p in flow.store.list_papers() for q in ("Q1", "Q2", "Q3")
    ]
    flow.answer(rows, by=HUMAN)  # people answered everything
    flow.submit_manual_review(by=HUMAN)
    flow.approve("review", by=HUMAN)
    assert flow.machine.current_checkpoint == "synthesis"


def test_a_failing_sample_paper_is_named_and_the_rest_wait(tmp_path: Path) -> None:
    flow = _flow(tmp_path)
    sample = review_calibration_sample(flow.store)
    bad = {sample[0]: {"answers": []}}  # invalid twice: the sample cannot complete
    outcome, seen = _run(flow, bad)
    assert not outcome.ok and outcome.stop_reason == "unanswered"
    assert set(seen) == set(sample)  # nobody outside the sample was answered
    assert outcome.reason is not None
    assert f"the rest wait for the calibration sample, which failed: {sample[0]}" in outcome.reason


def test_the_calibration_is_noted_after_the_approval(tmp_path: Path) -> None:
    from literate.core.machine import ApprovalError

    flow = _flow(tmp_path, papers=2)
    assert _run(flow)[0].ok
    verify_all(flow)
    with pytest.raises(ApprovalError):  # the gates pass, the machine refuses: nothing written
        flow.approve("review", by="agent")
    assert _events(flow, REVIEW_CALIBRATION_DONE) == []
    flow.approve("review", by=HUMAN)
    assert len(_events(flow, REVIEW_CALIBRATION_DONE)) == 1
