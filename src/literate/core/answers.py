"""The review agent's answers for one paper, checked against the protocol (SPEC §3.8 review).

The agent answers every question of the adopted protocol once (:data:`REVIEW_OUTPUT_SCHEMA`): a
found answer with a verbatim quote and its page, or ``found: false`` when the paper does not report
it. :func:`answers_from_output` checks the ids, the quote and page of every found answer, and each
answer against its question's ``answer_type``; the quote check itself runs in the stage.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import jsonschema

from literate.core.protocol import MAX_QUESTIONS, Protocol, Question

MAX_ANSWER = 2000
MAX_QUOTE = 1000
NOT_REPORTED = "not reported"
"""The answer text of a question the paper does not report."""
_ERROR_CHARS = 300


class AnswerError(ValueError):
    """Agent output that is not one valid answer per protocol question."""


REVIEW_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "minItems": 1,
            "maxItems": 2 * MAX_QUESTIONS,  # user and agent questions
            "items": {
                "type": "object",
                "properties": {
                    "question_id": {"type": "string", "pattern": r"^Q[1-9]\d*$"},
                    "found": {"type": "boolean"},
                    "answer": {"type": "string", "maxLength": MAX_ANSWER},
                    "quote": {"type": "string", "maxLength": MAX_QUOTE},
                    "page": {"type": "integer", "minimum": 1, "maximum": 10_000},
                },
                "required": ["question_id", "found", "answer"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["answers"],
    "additionalProperties": False,
}
"""What the review agent submits for one paper: one entry per question."""


@dataclass(frozen=True)
class DraftAnswer:
    """One checked answer before its quote check: ``quote`` and ``page`` are set when found."""

    question_id: str
    found: bool
    answer: str
    quote: str | None
    page: int | None


def answers_from_output(output: Any, protocol: Protocol) -> list[DraftAnswer]:
    """The agent's answers, one per protocol question, in protocol order.

    Raises:
        AnswerError: the output breaks the schema; a question is missing, unknown or repeated; a
            found answer has no quote or page, or breaks its question's type.
    """
    try:
        jsonschema.validate(output, REVIEW_OUTPUT_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise AnswerError(f"invalid review output: {_short(exc)}") from exc
    questions = {q.id: q for q in protocol.questions}
    given = [a["question_id"] for a in output["answers"]]
    problems = []
    repeated = sorted({i for i in given if given.count(i) > 1})
    if repeated:
        problems.append(f"answered more than once: {', '.join(repeated)}")
    unknown = [i for i in given if i not in questions]
    if unknown:
        problems.append(f"not in the protocol: {', '.join(unknown)}")
    missing = [i for i in questions if i not in given]
    if missing:
        problems.append(f"not answered: {', '.join(missing)}")
    if problems:
        raise AnswerError("invalid answers: " + "; ".join(problems))
    by_id = {a["question_id"]: a for a in output["answers"]}
    return [_checked(questions[qid], by_id[qid]) for qid in questions]


def _checked(question: Question, raw: dict[str, Any]) -> DraftAnswer:
    if not raw["found"]:
        return DraftAnswer(question.id, False, NOT_REPORTED, None, None)
    quote = " ".join(str(raw.get("quote", "")).split())
    page = raw.get("page")
    if not quote or page is None:
        raise AnswerError(f"{question.id}: a found answer needs a quote and a page")
    return DraftAnswer(question.id, True, typed_answer(question, raw["answer"]), quote, page)


def typed_answer(question: Question, answer: str) -> str:
    """``answer`` checked against the question's type, in its stored form.

    Raises:
        AnswerError: blank, or not a ``yes``/``no``, a number, or one of the categories.
    """
    text = " ".join(answer.split())
    if not text:
        raise AnswerError(f"{question.id}: the answer must not be blank")
    if question.answer_type == "yes_no":
        if text.lower() not in ("yes", "no"):
            raise AnswerError(f"{question.id}: a yes_no answer is yes or no, not {text[:40]!r}")
        return text.lower()
    if question.answer_type == "number":
        try:
            value = float(text.replace(",", ""))
        except ValueError as exc:
            raise AnswerError(
                f"{question.id}: a number answer must be a number, not {text[:40]!r}"
            ) from exc
        if not math.isfinite(value):
            raise AnswerError(f"{question.id}: a number answer must be finite")
        return text
    if question.answer_type == "category":
        for category in question.categories:
            if category.casefold() == text.casefold():
                return category
        raise AnswerError(
            f"{question.id}: {text[:40]!r} is not one of {', '.join(question.categories)}"
        )
    return text


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"
