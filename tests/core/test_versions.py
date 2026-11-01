"""Records carry over to a newly adopted protocol when what they depend on is unchanged (H1-11a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.answers import latest_human_answers
from literate.core.calibration import calibration_sample
from literate.core.decisions import FILTER_AGENT, latest_agent_decisions, latest_human_decisions
from literate.core.flow import PROTOCOL_ADOPTED, ProjectFlow
from literate.core.models import Decision, Event
from literate.core.protocol import Protocol, protocol_to_yaml
from literate.core.versions import (
    adopted_versions,
    question_versions,
    review_base,
    review_versions,
    screening_base,
    screening_versions,
)
from tests.stages.test_review import PROTOCOL as REVIEW_PROTOCOL
from tests.stages.test_review import _to_review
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
    assert review_versions(flow.store) == {2} and review_base(flow.store) == 2  # a new sample


def test_a_removed_question_answer_no_longer_counts(flow: ProjectFlow) -> None:
    flow.start_drafting("review", by="review-agent")
    flow.answer([_row(question="Q3", answer="QA", quote="We introduce LongBench", page=1)], HUMAN)
    _adopt(flow, _changed(questions=[REVIEW_PROTOCOL.questions[0].model_dump()]))
    assert latest_human_answers(flow.store) == {}
    assert review_versions(flow.store) == {2}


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
