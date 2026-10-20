"""The review agent's answers checked against the protocol (issue H4-1b)."""

from __future__ import annotations

from typing import Any

import pytest

from literate.core.answers import NOT_REPORTED, AnswerError, answers_from_output, typed_answer
from literate.core.models import Answer
from literate.core.protocol import Protocol, Question

PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(
        Question(id="Q1", text="Which benchmark is used?"),
        Question(id="Q2", text="Is the code released?", answer_type="yes_no"),
        Question(id="Q3", text="Longest context, in tokens?", answer_type="number"),
        Question(
            id="Q4", text="Task family?", answer_type="category", categories=("QA", "Summarisation")
        ),
    ),
)


def _found(qid: str, answer: str, page: int = 2) -> dict[str, Any]:
    return {"question_id": qid, "found": True, "answer": answer, "quote": "a quote", "page": page}


def _output(**changes: dict[str, Any]) -> dict[str, Any]:
    answers = {
        "Q1": _found("Q1", "  LongBench\n v2 "),
        "Q2": _found("Q2", "Yes"),
        "Q3": _found("Q3", "128,000"),
        "Q4": {"question_id": "Q4", "found": False, "answer": ""},
    }
    answers.update(changes)
    return {"answers": list(answers.values())}


def test_answers_in_protocol_order_and_typed() -> None:
    output = _output()
    output["answers"].reverse()
    drafts = answers_from_output(output, PROTOCOL)
    assert [d.question_id for d in drafts] == ["Q1", "Q2", "Q3", "Q4"]
    assert [d.answer for d in drafts] == ["LongBench v2", "yes", "128,000", NOT_REPORTED]
    assert drafts[0].quote == "a quote" and drafts[0].page == 2
    assert not drafts[3].found and drafts[3].quote is None and drafts[3].page is None


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ({"answers": _output()["answers"][:3]}, "not answered: Q4"),
        ({"answers": [*_output()["answers"], _found("Q9", "x")]}, "not in the protocol: Q9"),
        ({"answers": [*_output()["answers"], _found("Q1", "x")]}, "answered more than once: Q1"),
        (
            _output(Q1={"question_id": "Q1", "found": True, "answer": "x"}),
            "needs a quote and a page",
        ),
        (_output(Q1={**_found("Q1", "x"), "quote": "  "}), "needs a quote and a page"),
        (_output(Q2=_found("Q2", "maybe")), "yes_no answer is yes or no"),
        (_output(Q3=_found("Q3", "many")), "a number answer is digits"),
        (_output(Q3=_found("Q3", "inf")), "a number answer is digits"),
        (_output(Q3=_found("Q3", "1e5")), "a number answer is digits"),
        (_output(Q3=_found("Q3", "1_000")), "a number answer is digits"),
        (_output(Q3=_found("Q3", "12,34")), "a number answer is digits"),
        (_output(Q3=_found("Q3", "128k")), "a number answer is digits"),
        (_output(Q4=_found("Q4", "Translation")), "not one of QA, Summarisation"),
        (_output(Q1=_found("Q1", "   ")), "must not be blank"),
        (_output(Q1={**_found("Q1", "x"), "page": 0}), "invalid review output"),
        ({"answers": []}, "invalid review output"),
        ("all good", "invalid review output"),
    ],
)
def test_bad_answers_are_refused(output: Any, message: str) -> None:
    with pytest.raises(AnswerError, match=message):
        answers_from_output(output, PROTOCOL)


def test_a_category_is_stored_as_the_protocol_writes_it() -> None:
    assert typed_answer(PROTOCOL.questions[3], "  qa ") == "QA"


def test_an_answer_record_needs_its_quote_when_found() -> None:
    base = {"paper_id": "p", "question_id": "Q1", "answer": "x", "by": "review-agent"}
    with pytest.raises(ValueError, match="needs a quote and a page"):
        Answer(**base, quote="q")
    with pytest.raises(ValueError, match="has no quote or page"):
        Answer(**base, found=False, page=3)
    with pytest.raises(ValueError, match="has no quote check"):
        Answer(**base, found=False, quote_check="not_found")
    assert Answer(**base, found=False).quote is None


@pytest.mark.parametrize("number", ["128000", "128,000", "-0.5", "+3", "1,234,567.89"])
def test_plain_numbers_are_accepted(number: str) -> None:
    assert typed_answer(PROTOCOL.questions[2], number) == number
