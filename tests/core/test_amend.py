"""Amending the adopted protocol after scoping is approved (H1-11b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core import amend as amend_module
from literate.core.amend import (
    PROTOCOL_AMENDED,
    AmendError,
    ItemChange,
    amend_protocol,
    amendments,
    protocol_changes,
)
from literate.core.answers import latest_human_answers
from literate.core.brief import HEADINGS, section
from literate.core.decisions import latest_human_decisions
from literate.core.flow import BRIEF_FAILED, ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.protocol import Protocol, ProtocolError, protocol_to_yaml
from literate.core.versions import adopted_versions
from tests.stages.test_review import PROTOCOL, _to_review
from tests.stages.test_review_people import _row

HUMAN = "dana"


def _text(**changes: Any) -> str:
    return protocol_to_yaml(Protocol.model_validate({**PROTOCOL.model_dump(), **changes}))


def _questions(**q2: Any) -> list[dict[str, Any]]:
    questions = [q.model_dump() for q in PROTOCOL.questions]
    questions[1] = {**questions[1], **q2}
    return questions


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    _to_review(flow)  # filter approved by people; review drafting
    return flow


def _written(flow: ProjectFlow) -> tuple[int, int, int]:
    store = flow.store
    return (
        len(store.list_versions("protocol")),
        len(store.read("events")),
        store.meta.protocol_version,
    )


def test_changes_are_listed_by_id() -> None:
    new = Protocol.model_validate(
        {
            **PROTOCOL.model_dump(),
            "review_question": "Another question?",
            "inclusion": [
                {"id": "I1", "text": "Evaluates a model"},
                {"id": "I2", "text": "In 2020+"},
            ],
            "questions": _questions(answer_type="text")[:2],
        }
    )
    changes = protocol_changes(PROTOCOL, new)
    assert changes.review_question and not changes.other and changes.any
    assert changes.criteria == (
        ItemChange(id="I1", change="changed"),
        ItemChange(id="I2", change="added"),
    )
    assert changes.questions == (
        ItemChange(id="Q2", change="changed"),
        ItemChange(id="Q3", change="removed"),
    )
    assert not protocol_changes(PROTOCOL, PROTOCOL).any


def test_a_criteria_change_goes_back_to_filter(flow: ProjectFlow) -> None:
    text = _text(inclusion=[{"id": "I1", "text": "Evaluates a large language model"}])
    amendment = amend_protocol(flow, text, "  Narrow to large models.  ", by=HUMAN)
    assert (amendment.from_version, amendment.version, amendment.went_back_to) == (1, 2, "filter")
    assert amendment.reason == "Narrow to large models." and amendment.by == HUMAN
    store = flow.store
    assert store.meta.protocol_version == 2 and adopted_versions(store) == [1, 2]
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("filter", "awaiting_review")
    assert latest_human_decisions(store) == {}  # screened under other criteria: screen again
    (event,) = [e for e in store.read("events") if e.kind == PROTOCOL_AMENDED]
    assert event.by == HUMAN and event.stage == "review"
    assert event.data["changes"]["criteria"] == [{"id": "I1", "change": "changed"}]
    kinds = [e.kind for e in store.read("events")]
    assert kinds[-3:] == [PROTOCOL_AMENDED, "stage.go_back", "brief.updated"]
    assert "Narrow to large models." in store.read("events")[-2].data["note"]
    assert amendments(store) == [amendment]


def test_a_question_change_at_review_keeps_the_rest(flow: ProjectFlow) -> None:
    flow.answer(
        [_row(), _row(question="Q2", answer="yes", quote="All code and data", page=2)], HUMAN
    )
    amendment = amend_protocol(
        flow, _text(questions=_questions(text="Are code and data released?")), "Data too.", HUMAN
    )
    assert amendment.went_back_to is None  # review is the stage in progress
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("review", "drafting")
    assert len(latest_human_decisions(flow.store)) == 4  # the screening stands
    assert set(latest_human_answers(flow.store)["p-long"]) == {"Q1"}  # Q2 asks again


def test_a_question_change_after_review_goes_back_to_review(flow: ProjectFlow) -> None:
    machine = flow.machine  # the review gates are not under test: the machine alone moves on
    machine.submit("review", by=HUMAN)
    machine.approve("review", by=HUMAN)
    amendment = amend_protocol(
        flow, _text(questions=_questions(text="Released?")), "Shorter.", HUMAN
    )
    assert amendment.went_back_to == "review"
    assert (flow.machine.current_checkpoint, flow.machine.status) == ("review", "awaiting_review")


def test_a_review_question_change_moves_no_stage(flow: ProjectFlow) -> None:
    amendment = amend_protocol(
        flow, _text(review_question="How are LLMs tested?"), "Wording.", HUMAN
    )
    assert amendment.went_back_to is None and amendment.changes.review_question
    assert flow.machine.current_checkpoint == "review"
    assert len(latest_human_decisions(flow.store)) == 4


def test_the_brief_shows_the_amended_protocol(flow: ProjectFlow) -> None:
    amend_protocol(flow, _text(review_question="How are LLMs tested?"), "Wording.", HUMAN)
    _, brief = flow.store.read_latest("brief") or (0, "")
    assert "How are LLMs tested? (protocol v2)" in (section(brief, HEADINGS[1]) or "")
    decisions = section(brief, HEADINGS[2]) or ""
    assert "Protocol amended by dana (v1 → v2): Wording." in decisions
    assert "_None yet._" not in decisions


def test_a_failed_brief_is_recorded_and_the_amendment_stands(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(text: str, line: str) -> str:
        raise ValueError("disk full")

    monkeypatch.setattr(amend_module, "append_decision", broken)
    amend_protocol(flow, _text(review_question="How are LLMs tested?"), "Wording.", HUMAN)
    assert flow.store.meta.protocol_version == 2
    assert flow.store.read("events")[-1].kind == BRIEF_FAILED


@pytest.mark.parametrize(
    ("text", "reason", "by", "error"),
    [
        (_text(review_question="Q?"), "Why", "auto", ApprovalError),
        (_text(review_question="Q?"), "Why", "filter-agent", ApprovalError),
        (_text(review_question="Q?"), "   ", HUMAN, AmendError),
        (_text(review_question="Q?"), "x" * 1001, HUMAN, AmendError),
        (_text(), "No change.", HUMAN, AmendError),
        ("questions: [", "Broken.", HUMAN, ProtocolError),
    ],
)
def test_a_refused_amendment_writes_nothing(
    flow: ProjectFlow, text: str, reason: str, by: str, error: type[Exception]
) -> None:
    before = _written(flow)
    with pytest.raises(error):
        amend_protocol(flow, text, reason, by)
    assert _written(flow) == before


def test_no_amendment_before_scoping_is_approved(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early review", "scoping")
    flow.approve("project", by=HUMAN)
    with pytest.raises(TransitionError, match="edit the draft instead"):
        amend_protocol(flow, _text(), "Why", HUMAN)


def test_research_question_changes_are_listed_and_a_mapping_is_other() -> None:
    research = ({"id": "RQ1", "text": "Which benchmarks?"},)
    mapped = Protocol.model_validate(
        {
            **PROTOCOL.model_dump(),
            "research_questions": research,
            "questions": _questions(serves=["RQ1"]),
        }
    )
    changes = protocol_changes(PROTOCOL, mapped)
    assert changes.research_questions == (ItemChange(id="RQ1", change="added"),)
    assert changes.questions == () and changes.other and changes.any  # no record depends on it
    reworded = Protocol.model_validate(
        {**mapped.model_dump(), "research_questions": [{"id": "RQ1", "text": "Which tests?"}]}
    )
    changes = protocol_changes(mapped, reworded)
    assert changes.research_questions == (ItemChange(id="RQ1", change="changed"),)
    assert not changes.other and changes.questions == ()


def test_a_change_of_kind_is_a_question_change(flow: ProjectFlow) -> None:
    amendment = amend_protocol(
        flow, _text(questions=_questions(answer_type="text", kind="gap")), "Q2 is a gap", HUMAN
    )
    assert amendment.changes.questions == (ItemChange(id="Q2", change="changed"),)
