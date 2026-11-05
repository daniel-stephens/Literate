"""Records carry over to a newly adopted protocol when what they depend on is unchanged (H1-11a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.answers import (
    REVIEW_AGENT,
    REVIEW_CALIBRATION_DONE,
    answered_papers,
    latest_agent_answers,
    latest_human_answers,
    record_review_calibration,
    review_calibration_report,
    review_calibration_sample,
    verification,
)
from literate.core.calibration import CALIBRATION_DONE, calibration_sample, record_calibration
from literate.core.decisions import (
    FILTER_AGENT,
    included_papers,
    latest_agent_decisions,
    latest_human_decisions,
)
from literate.core.flow import PROTOCOL_ADOPTED, ProjectFlow
from literate.core.models import Answer, Decision, Event, PaperRecord
from literate.core.protocol import Protocol, protocol_to_yaml
from literate.core.versions import (
    adopted_versions,
    question_versions,
    review_base,
    review_bases,
    review_versions,
    screening_base,
    screening_versions,
)
from literate.core.views import checkpoint_view
from tests.stages.test_review import PAGES, _to_review
from tests.stages.test_review import PROTOCOL as REVIEW_PROTOCOL
from tests.stages.test_review_people import _row

HUMAN = "dana"


def _adopt(flow: ProjectFlow, protocol: Protocol) -> int:
    """Adopt ``protocol`` as the next version, as approving scoping again would."""
    store = flow.store
    version = store.write_version("protocol", protocol_to_yaml(protocol))
    store.update_meta(protocol_version=version)
    store.append(
        "events", Event(kind=PROTOCOL_ADOPTED, stage="scoping", by=HUMAN, data={"version": version})
    )
    return version


def _changed(**changes: object) -> Protocol:
    return Protocol.model_validate({**REVIEW_PROTOCOL.model_dump(), **changes})


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow, start=False)  # people screened under v1; review not started
    return flow


def test_one_adopted_version_counts_only_itself(flow: ProjectFlow) -> None:
    assert adopted_versions(flow.store) == [1]
    assert screening_versions(flow.store) == {1} == review_versions(flow.store)
    assert question_versions(flow.store) == {"Q1": {1}, "Q2": {1}, "Q3": {1}}
    assert screening_base(flow.store) == 1 == review_base(flow.store)


def test_screening_carries_over_when_the_criteria_are_unchanged(flow: ProjectFlow) -> None:
    before = latest_human_decisions(flow.store)
    sample = calibration_sample(flow.store)
    _adopt(flow, _changed(review_question="How are LLMs evaluated on very long documents?"))
    assert screening_versions(flow.store) == {1, 2}
    assert latest_human_decisions(flow.store) == before  # still current under v2
    assert calibration_sample(flow.store) == sample  # the same sample: seeded by v1


@pytest.mark.parametrize(
    "criteria",
    [
        {"inclusion": [{"id": "I1", "text": "Evaluates a large language model"}]},  # reworded
        {"exclusion": [{"id": "E1", "text": "Not in English"}]},  # added
    ],
)
def test_screening_is_not_current_once_the_criteria_change(
    flow: ProjectFlow, criteria: dict[str, object]
) -> None:
    _adopt(flow, _changed(**criteria))
    assert screening_versions(flow.store) == {2} and screening_base(flow.store) == 2
    assert latest_human_decisions(flow.store) == {}


def test_answers_carry_over_per_unchanged_question(flow: ProjectFlow) -> None:
    flow.start_drafting("review", by="review-agent")
    flow.answer(
        [_row(), _row(question="Q2", answer="yes", quote="All code and data", page=2)], HUMAN
    )
    questions = list(REVIEW_PROTOCOL.model_dump()["questions"])
    questions[1] = {**questions[1], "text": "Are the code and data released?"}  # Q2 reworded
    _adopt(flow, _changed(questions=questions))
    assert question_versions(flow.store) == {"Q1": {1, 2}, "Q2": {2}, "Q3": {1, 2}}
    assert set(latest_human_answers(flow.store)["p-long"]) == {"Q1"}  # Q2 needs a new answer
    assert review_versions(flow.store) == {2}  # the review calibration is checked again
    assert review_base(flow.store) == 1  # on the same, blind sample (Q1 and Q3 still count)


def test_a_removed_question_answer_no_longer_counts(flow: ProjectFlow) -> None:
    flow.start_drafting("review", by="review-agent")
    flow.answer([_row(question="Q3", answer="QA", quote="We introduce LongBench", page=1)], HUMAN)
    _adopt(flow, _changed(questions=[REVIEW_PROTOCOL.questions[0].model_dump()]))
    assert latest_human_answers(flow.store) == {}
    assert review_versions(flow.store) == {2} and review_base(flow.store) == 1  # Q1 is shared


def test_an_unchanged_reapproval_keeps_everything(flow: ProjectFlow) -> None:
    flow.start_drafting("review", by="review-agent")
    flow.answer([_row()], HUMAN)
    _adopt(flow, REVIEW_PROTOCOL)  # the same protocol, adopted again as v2
    assert review_versions(flow.store) == {1, 2} and review_base(flow.store) == 1
    assert set(latest_human_answers(flow.store)["p-long"]) == {"Q1"}
    assert len(latest_human_decisions(flow.store)) == 4


def test_an_unreadable_old_version_is_only_not_matched(flow: ProjectFlow) -> None:
    flow.store.append(  # an adoption whose file is missing
        "events", Event(kind=PROTOCOL_ADOPTED, stage="scoping", by=HUMAN, data={"version": 9})
    )
    assert adopted_versions(flow.store) == [1, 9]
    assert screening_versions(flow.store) == {1}
    assert len(latest_human_decisions(flow.store)) == 4


def test_going_back_and_reapproving_scoping_keeps_the_screening(flow: ProjectFlow) -> None:
    flow.go_back("scoping", "fix the review question's wording", by=HUMAN)
    text = protocol_to_yaml(_changed(review_question="How are LLMs evaluated on long inputs?"))
    assert flow.edit_protocol(text, by=HUMAN) == 2
    flow.approve("scoping", by=HUMAN)
    assert flow.store.meta.protocol_version == 2 and adopted_versions(flow.store) == [1, 2]
    assert len(latest_human_decisions(flow.store)) == 4  # before H1-11a: none


def test_agent_decisions_follow_the_criteria_too(flow: ProjectFlow) -> None:
    agent = Decision(
        paper_id="p-long",
        stage="filter",
        decision="include",
        criterion="I1",
        reason="agent",
        confidence=0.8,
        by=FILTER_AGENT,
        protocol_version=1,
    )
    flow.store.append("decisions", agent)
    _adopt(flow, _changed(review_question="How are LLMs evaluated on long inputs?"))
    assert set(latest_agent_decisions(flow.store)) == {"p-long"}
    _adopt(flow, _changed(inclusion=[{"id": "I1", "text": "Evaluates a language model"}]))
    assert latest_agent_decisions(flow.store) == {}


def _answer(paper: str, question: str, by: str, version: int = 1) -> Answer:
    return Answer(
        paper_id=paper,
        question_id=question,
        answer="yes",
        quote="We introduce LongBench",
        page=1,
        by=by,
        protocol_version=version,
    )


def _library(flow: ProjectFlow, n: int = 10) -> None:
    """``n`` more included papers with text, so the review sample (5) is a real choice."""
    for i in range(n):
        flow.store.write_paper(PaperRecord(id=f"p{i}", title=f"Paper {i}", source="upload"))
        flow.store.write_pages(f"p{i}", PAGES)
    flow.machine.go_back("filter", "more papers", by=HUMAN)
    flow.decide([(f"p{i}", "include", "I1", "fits") for i in range(n)], by=HUMAN)


def _reworded(*ids: str, how: str = "reworded") -> list[dict[str, object]]:
    return [
        {**q.model_dump(), "text": f"{q.text} ({how})"} if q.id in ids else q.model_dump()
        for q in REVIEW_PROTOCOL.questions
    ]


def test_the_review_sample_stays_while_any_question_is_unchanged(flow: ProjectFlow) -> None:
    _library(flow)
    sample = review_calibration_sample(flow.store)
    assert len(sample) == 5
    _adopt(flow, _changed(questions=_reworded("Q2")))  # v2: Q2'
    assert review_calibration_sample(flow.store) == sample
    v3 = [  # Q1 and Q3 reworded, v2's Q2' kept: shares only with v2, whose base is v1
        q if q["id"] == "Q2" else {**q, "text": f"{q['text']} (v3)"} for q in _reworded("Q2")
    ]
    _adopt(flow, _changed(questions=v3))
    assert review_base(flow.store) == 1 and review_calibration_sample(flow.store) == sample
    _adopt(flow, _changed(questions=_reworded("Q1", "Q2", "Q3", how="new")))  # none shared
    assert review_base(flow.store) == 4 and review_calibration_sample(flow.store) != sample


def test_answers_from_a_line_that_merged_in_must_be_given_again_on_the_sample(
    flow: ProjectFlow,
) -> None:
    _library(flow)
    sample = review_calibration_sample(flow.store)  # v1's blind sample
    new = _reworded("Q1", "Q2", "Q3", how="new")
    _adopt(flow, _changed(questions=new))  # v2: every question replaced, its own sample
    for paper in sample:  # answered under v2, outside v2's sample, after seeing the agent's
        for q in ("Q2", "Q3"):
            flow.store.append("answers", _answer(paper, q, HUMAN, version=2))
    merged = [REVIEW_PROTOCOL.questions[0].model_dump(), *new[1:]]  # v1's Q1 with v2's Q2, Q3
    v3 = _changed(questions=merged)
    _adopt(flow, v3)
    assert review_bases(flow.store) == {1: 1, 2: 2, 3: 1}
    assert review_base(flow.store) == 1 and review_calibration_sample(flow.store) == sample
    for paper in sample:
        flow.store.append("answers", _answer(paper, "Q1", HUMAN, version=1))
        for q in ("Q1", "Q2", "Q3"):
            flow.store.append("answers", _answer(paper, q, REVIEW_AGENT, version=3))
    assert {"Q2", "Q3"} <= set(latest_human_answers(flow.store)[sample[0]])  # they carry over
    report = review_calibration_report(flow.store, v3)
    assert report.unchecked == tuple(sample) and not report.complete  # but not into calibration
    assert report.again == tuple(f"{p} {q}" for p in sample for q in ("Q2", "Q3"))
    other = next(p for p in included_papers(flow.store) if p not in sample)
    flow.store.append("answers", _answer(other, "Q1", REVIEW_AGENT, version=3))  # an agent's final
    lines = checkpoint_view(flow.store, "review").lines
    (calibration,) = [line for line in lines if line.startswith("calibration:")]
    assert f"; to give again: {sample[0]} Q2, {sample[0]} Q3" in calibration  # the CLI names them
    for paper in sample:
        for q in ("Q2", "Q3"):
            flow.store.append("answers", _answer(paper, q, HUMAN, version=3))
    report = review_calibration_report(flow.store, v3)
    assert report.complete and report.compared == 3 * len(sample) and report.again == ()


def test_a_verified_answer_from_another_line_counts_for_the_calibration(
    flow: ProjectFlow,
) -> None:
    _library(flow)
    sample = review_calibration_sample(flow.store)
    new = _reworded("Q1", "Q2", "Q3", how="new")
    _adopt(flow, _changed(questions=new))  # v2, its own line
    paper = sample[0]
    carried = _answer(paper, "Q2", REVIEW_AGENT, version=2)  # the agent's, under v2
    flow.store.append("answers", carried)
    v3 = _changed(questions=[REVIEW_PROTOCOL.questions[0].model_dump(), *new[1:]])
    _adopt(flow, v3)  # base 1: v2's agent answer still stands under v3
    record = verification(carried, HUMAN, flow.store.meta.protocol_version)
    assert (record.protocol_version, record.verified_by) == (3, HUMAN)
    flow.store.append("answers", record)
    assert f"{paper} Q2" not in review_calibration_report(flow.store, v3).again  # it counts


def test_agent_answers_carry_over_per_question(flow: ProjectFlow) -> None:
    for q in ("Q1", "Q2", "Q3"):
        flow.store.append("answers", _answer("p-long", q, REVIEW_AGENT))
    _adopt(flow, _changed(questions=_reworded("Q2")))
    assert set(latest_agent_answers(flow.store)["p-long"]) == {"Q1", "Q3"}
    assert answered_papers(flow.store, _changed(questions=_reworded("Q2"))) == set()


def test_a_recorded_calibration_counts_while_the_criteria_are_unchanged(
    flow: ProjectFlow,
) -> None:
    for paper in calibration_sample(flow.store):  # the agent screens the whole sample
        flow.store.append(
            "decisions",
            Decision(
                paper_id=paper,
                stage="filter",
                decision="include",
                criterion="I1",
                reason="agent",
                confidence=0.8,
                by=FILTER_AGENT,
                protocol_version=1,
            ),
        )
    assert record_calibration(flow.store) is not None
    done = [e for e in flow.store.read("events") if e.kind == CALIBRATION_DONE]
    _adopt(flow, _changed(review_question="How are LLMs evaluated on long inputs?"))
    assert record_calibration(flow.store) is not None
    assert [e for e in flow.store.read("events") if e.kind == CALIBRATION_DONE] == done  # once


def test_a_recorded_review_calibration_counts_while_the_questions_are_unchanged(
    flow: ProjectFlow,
) -> None:
    for paper in review_calibration_sample(flow.store):
        for q in ("Q1", "Q2", "Q3"):
            flow.store.append("answers", _answer(paper, q, REVIEW_AGENT))
            flow.store.append("answers", _answer(paper, q, HUMAN))
    assert record_review_calibration(flow.store, REVIEW_PROTOCOL).complete

    def recorded() -> int:
        return sum(e.kind == REVIEW_CALIBRATION_DONE for e in flow.store.read("events"))

    _adopt(flow, _changed(review_question="How are LLMs evaluated on long inputs?"))
    record_review_calibration(flow.store, REVIEW_PROTOCOL)
    assert recorded() == 1  # the same questions: already recorded
    _adopt(flow, _changed(questions=_reworded("Q2")))
    assert not record_review_calibration(flow.store, _changed(questions=_reworded("Q2"))).complete
    assert recorded() == 1


def test_an_adoption_without_its_event_is_known_from_its_records(flow: ProjectFlow) -> None:
    store = flow.store
    store.write_version("protocol", protocol_to_yaml(REVIEW_PROTOCOL))  # v2, adopted silently
    store.update_meta(protocol_version=2)
    _adopt(flow, _changed(review_question="How are LLMs evaluated on long inputs?"))  # v3
    assert adopted_versions(store) == [1, 3]  # v2 left no event and no record
    assert len(latest_human_decisions(store)) == 4  # made under v1, known from its decisions


def test_a_change_of_kind_needs_new_answers_but_a_mapping_change_does_not(
    flow: ProjectFlow,
) -> None:
    flow.start_drafting("review", by="review-agent")
    flow.answer([_row()], HUMAN)  # Q1 answered under v1
    research = [{"id": "RQ1", "text": "Which benchmarks?"}]
    questions = [q.model_dump() for q in REVIEW_PROTOCOL.questions]
    questions[0] = {**questions[0], "serves": ["RQ1"]}  # mapped to a research question
    _adopt(flow, _changed(research_questions=research, questions=questions))
    assert question_versions(flow.store)["Q1"] == {1, 2}
    assert set(latest_human_answers(flow.store)["p-long"]) == {"Q1"}  # still counts
    questions[0] = {**questions[0], "kind": "gap"}  # now answered across papers instead
    _adopt(flow, _changed(research_questions=research, questions=questions))
    assert question_versions(flow.store)["Q1"] == {3}
    assert latest_human_answers(flow.store) == {}
