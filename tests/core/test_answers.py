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


# ---- output rules (H6-1b) ------------------------------------------------------------------------


def _rules_problem(output: dict[str, Any]) -> str | None:
    from literate.core.answers import REVIEW_OUTPUT_SCHEMA, review_output_rules
    from literate.runtime.base import validate_output

    rules = review_output_rules(PROTOCOL)
    return validate_output(output, REVIEW_OUTPUT_SCHEMA) or validate_output(output, rules)


def test_rules_accept_a_valid_output() -> None:
    assert _rules_problem(_output()) is None
    assert _rules_problem(_output(Q4=_found("Q4", "QA"))) is None


@pytest.mark.parametrize(
    ("output", "named"),
    [
        (_output(Q4=_found("Q4", "inductive, multi-branch reasoning")), "inductive, multi-branch"),
        (_output(Q2=_found("Q2", "probably")), "probably"),
        (_output(Q3=_found("Q3", "about 128k")), "about 128k"),
        (_output(Q1=_found("Q1", "   ")), "'   '"),
        (_output(Q1={"question_id": "Q1", "found": True, "answer": "x"}), "'quote'"),
        (_output(Q1={"question_id": "Q1", "found": True, "answer": "x", "quote": "q"}), "'page'"),
        (_output(Q1={**_found("Q1", "x"), "quote": " \n "}), "' \\n '"),
        # a question left out is named, whatever took its place (#747)
        ({"answers": [*_output()["answers"][:3], _found("Q9", "x")]}, "has no entry for Q4"),
        ({"answers": _output()["answers"][:3]}, "has no entry for Q4"),
        ({"answers": [*_output()["answers"], _found("Q1", "x")]}, "has 5 items, needs at most 4"),
        (  # and it is told what to do with several values for one question (#747)
            {"answers": [*_output()["answers"], _found("Q1", "x")]},
            "needs at most 4: give exactly one entry for each question. When the paper reports "
            "several values for a question, give the single value the question asks for",
        ),
        (  # the right count with one question twice and one left out
            {"answers": [*_output()["answers"][:3], _found("Q1", "x")]},
            "has no entry for Q4; give exactly one entry for each question",
        ),
    ],
)
def test_rules_name_what_is_wrong(output: dict[str, Any], named: str) -> None:
    problem = _rules_problem(output)
    assert problem is not None and named in problem


def test_rules_leave_a_not_found_answer_alone() -> None:
    absent = {"question_id": "Q4", "found": False, "answer": "not one of the categories"}
    assert _rules_problem(_output(Q4=absent)) is None


def test_whatever_the_rules_accept_answers_from_output_accepts() -> None:
    import random

    rng = random.Random(11)
    valid = {
        "Q1": ["LongBench", "  x\n y "],
        "Q2": ["yes", "No", " YES "],
        "Q3": ["128,000", " -0.5 ", "+7", 0, 80, -0.5, 1e-05],
        "Q4": ["QA", "Summarisation"],
    }
    invalid = {
        "Q1": ["", "  ", 42],
        "Q2": ["maybe", "y", "", 1],
        "Q3": ["1e5", "12 000", "1,23", "0.", ""],
        "Q4": ["qa", " QA", "Other", ""],
    }
    accepted = rejected = 0
    for _ in range(3000):
        answers = []
        for qid in rng.sample(list(valid), k=4):
            entry: dict[str, Any] = {
                "question_id": qid,
                "found": rng.random() < 0.8,
                "answer": rng.choice(valid[qid] if rng.random() < 0.9 else invalid[qid]),
            }
            if rng.random() < 0.05:
                del entry["answer"]
            if rng.random() < 0.95:
                entry["quote"] = rng.choice(["a quote", "q", "a quote", " "])
            if rng.random() < 0.95:
                entry["page"] = rng.choice([1, 3])
            answers.append(entry)
        output = {"answers": answers}
        if _rules_problem(output) is None:
            accepted += 1
            answers_from_output(output, PROTOCOL)  # must not raise
        else:
            rejected += 1
    assert accepted > 100 and rejected > 100  # both sides were exercised


# ---- JSON numbers and found: false without an answer (H8-9) --------------------------------------


@pytest.mark.parametrize(
    ("number", "stored"), [(0, "0"), (80, "80"), (-0.5, "-0.5"), (1e-05, "0.00001"), (2.0, "2.0")]
)
def test_a_json_number_is_stored_as_its_text(number: float, stored: str) -> None:
    output = _output(Q3={**_found("Q3", "x"), "answer": number})
    assert _rules_problem(output) is None
    assert answers_from_output(output, PROTOCOL)[2].answer == stored


@pytest.mark.parametrize("qid", ["Q1", "Q2", "Q4"])
def test_a_json_number_is_refused_for_other_questions(qid: str) -> None:
    output = _output(**{qid: {**_found(qid, "x"), "answer": 1}})
    problem = _rules_problem(output)
    assert problem is not None  # a correction turn: Q4's enum, the others' string type
    assert ("is not of type 'string'" if qid != "Q4" else "is not one of") in problem
    with pytest.raises(AnswerError, match=f"{qid}: .* answer is text, not 1"):
        answers_from_output(output, PROTOCOL)


def test_found_false_needs_no_answer() -> None:
    output = _output(Q4={"question_id": "Q4", "found": False})
    assert _rules_problem(output) is None
    assert answers_from_output(output, PROTOCOL)[3].answer == NOT_REPORTED


def test_found_true_still_needs_an_answer() -> None:
    output = _output(Q1={"question_id": "Q1", "found": True, "quote": "a quote", "page": 2})
    problem = _rules_problem(output)
    assert problem is not None and "'answer' is a required property" in problem
    with pytest.raises(AnswerError, match="Q1: a found answer needs an answer"):
        answers_from_output(output, PROTOCOL)


# ---- numbers that are not finite, or too large to store (#435) -----------------------------------


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_a_number_that_is_not_finite_gets_a_correction_not_a_failed_paper(number: float) -> None:
    output = _output(Q3={**_found("Q3", "x"), "answer": number})
    problem = _rules_problem(output)
    assert problem is not None
    assert "answers/2/answer: the number is not finite (NaN or Infinity)" in problem


@pytest.mark.parametrize("number", [10**18 + 1, -(10**18) - 1, 10**400, 1e300])
def test_a_json_number_too_large_to_store_is_refused_by_the_rules(number: float) -> None:
    output = _output(Q3={**_found("Q3", "x"), "answer": number})
    problem = _rules_problem(output)
    assert problem is not None and "answers/2/answer" in problem


def test_the_final_check_refuses_a_json_number_longer_than_the_stored_length() -> None:
    # the agent's path only: a person's own answer keeps having no such limit here
    from literate.core.answers import MAX_ANSWER, typed_answer

    huge = _output(Q3={**_found("Q3", "x"), "answer": 10 ** (MAX_ANSWER + 1)})
    with pytest.raises(AnswerError, match="Q3: the number is longer than 2000 characters"):
        answers_from_output(huge, PROTOCOL)
    number = next(q for q in PROTOCOL.extract_questions if q.answer_type == "number")
    assert typed_answer(number, "9" * (MAX_ANSWER + 1)) == "9" * (MAX_ANSWER + 1)


def test_a_range_breach_does_not_repeat_a_very_long_number() -> None:
    problem = _rules_problem(_output(Q3={**_found("Q3", "x"), "answer": 10**400}))
    assert problem is not None and len(problem) < 250
    assert "is out of range: it must be at most 1000000000000000000" in problem


def test_the_largest_json_number_still_passes() -> None:
    output = _output(Q3={**_found("Q3", "x"), "answer": 10**18})
    assert _rules_problem(output) is None
    assert answers_from_output(output, PROTOCOL)[2].answer == str(10**18)
