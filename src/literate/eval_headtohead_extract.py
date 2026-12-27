"""The head-to-head eval's extraction scores (SPEC §6, #944, part 2 of #716).

A review's extraction table is its answer key's ``extraction.yaml`` (``eval/headtohead/README.md``):
for each included paper, the review's answer to each scored question. Each review answer is held
to its question's type as the agent's answers are (``typed_answer``), so the two are compared in
the same canonical form, by code where the type allows (``category``, ``yes_no``, ``number``).
A free-text answer is not scored here: it becomes a :class:`JudgeItem` for the independent judge
(part 3). Quote checks are counted over every found answer.

Pure functions: nothing here calls a model or writes a file.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.core.answers import AnswerError, typed_answer
from literate.core.models import QuoteCheck
from literate.core.protocol import AnswerType, Question, protocol_from_yaml
from literate.eval_headtohead import AnswerKey, wilson
from literate.evaluation import EvalError

CODED: frozenset[str] = frozenset({"category", "yes_no", "number"})
"""Answer types compared with the review's answer by code; ``text`` goes to the judge."""

EXTRACTION_FILE = "extraction.yaml"


class ExtractionFile(BaseModel):
    """``extraction.yaml``: the review's answers, by paper key and question id."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    licence: str
    questions: tuple[str, ...] = Field(min_length=1)
    """The question ids scored, in the order reported."""
    papers: dict[str, dict[str, str]] = Field(min_length=1)


class GoldAnswers(BaseModel):
    """A loaded extraction table: each scored question as the key's protocol has it, and each
    review answer in its canonical form (:func:`typed_answer`)."""

    model_config = ConfigDict(frozen=True)

    source: str
    licence: str
    questions: dict[str, Question]
    """Each scored question by id, in the order of the file."""
    papers: dict[str, dict[str, str]]

    @property
    def kinds(self) -> dict[str, AnswerType]:
        """Each scored question id and its answer type."""
        return {q: question.answer_type for q, question in self.questions.items()}


def load_gold_answers(key_dir: Path, key: AnswerKey) -> GoldAnswers | None:
    """The extraction table of ``key``, or ``None`` when its folder has no ``extraction.yaml``.

    Raises:
        EvalError: the file cannot be read or is not valid (empty, or a question repeated), names
            a question the protocol does not extract per paper (a gap question is answered by the
            synthesis), a paper the key does not list or did not include, leaves a scored answer
            out, or gives one its question's type does not allow (the error names paper and
            question).
    """
    path = key_dir / EXTRACTION_FILE
    if not path.exists():
        return None
    try:
        listed = ExtractionFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise EvalError(f"cannot read the extraction table {path}: {exc}") from exc
    repeated = sorted({q for q in listed.questions if listed.questions.count(q) > 1})
    if repeated:
        raise EvalError(f"{path}: the questions {', '.join(repeated)} are repeated")
    asked = {q.id: q for q in protocol_from_yaml(key.protocol).extract_questions}
    unknown = [q for q in listed.questions if q not in asked]
    if unknown:
        raise EvalError(f"{path}: the protocol has no per-paper question {', '.join(unknown)}")
    decisions = {p.key: p.decision for p in key.papers}
    for paper, answers in listed.papers.items():
        if decisions.get(paper) != "include":
            raise EvalError(f"{path}: paper {paper} is not an included paper of the key")
        left_out = [q for q in listed.questions if q not in answers]
        extra = [q for q in answers if q not in listed.questions]
        if left_out or extra:
            raise EvalError(
                f"{path}: paper {paper} must answer exactly {', '.join(listed.questions)}"
            )
    canonical: dict[str, dict[str, str]] = {}
    for paper, answers in listed.papers.items():
        try:
            canonical[paper] = {q: typed_answer(asked[q], answers[q]) for q in listed.questions}
        except AnswerError as exc:  # the message starts with the question id
            raise EvalError(f"{path}: paper {paper}, {exc}") from exc
    return GoldAnswers(
        source=listed.source,
        licence=listed.licence,
        questions={q: asked[q] for q in listed.questions},
        papers=canonical,
    )


class AgentAnswer(BaseModel):
    """The agent's latest answer to one question for one paper of the key."""

    model_config = ConfigDict(frozen=True)

    key: str
    question: str
    found: bool
    answer: str
    quote: str | None = None
    quote_check: QuoteCheck | None = None


class QuestionScores(BaseModel):
    """One question's counts over the papers with a review answer."""

    model_config = ConfigDict(frozen=True)

    kind: AnswerType
    correct: int = 0
    wrong: int = 0
    missing: int = 0
    """Not answered, or answered "not reported" (``found: false``)."""
    to_judge: int = 0
    """Free-text answers, left to the judge."""


class WrongAnswer(BaseModel):
    """A coded answer that differs from the review's."""

    model_config = ConfigDict(frozen=True)

    key: str
    question: str
    gold: str
    answer: str
    quote: str | None


class JudgeItem(BaseModel):
    """A free-text answer to rate against the review's (part 3): ``answer`` ``None`` when the
    agent gave none, which the judge does not rate."""

    model_config = ConfigDict(frozen=True)

    key: str
    question: str
    gold: str
    answer: str | None
    quote: str | None


class QuoteScores(BaseModel):
    """The quote checks of every found answer (SPEC §2 rule 2)."""

    model_config = ConfigDict(frozen=True)

    found_answers: int
    exact: int
    fuzzy: int
    wrong_page: int
    not_found: int
    unchecked: int
    verified_rate: float | None
    """``(exact + fuzzy) / found_answers``."""
    not_found_rate: float | None


class ExtractionScores(BaseModel):
    """The agent's answers against the review's table."""

    model_config = ConfigDict(frozen=True)

    papers: int
    """Papers with a review answer."""
    per_question: dict[str, QuestionScores]
    coded_elements: int
    """Coded (paper, question) pairs: correct, wrong and missing."""
    coded_accuracy: float | None
    coded_ci95: tuple[float, float] | None
    wrong: tuple[WrongAnswer, ...]
    judge: tuple[JudgeItem, ...]


def _number(canonical: str) -> float:
    return float(canonical.replace(",", ""))


def same_answer(question: Question, gold: str, answer: str) -> bool:
    """Whether a coded answer is the review's: both are put in their canonical form
    (:func:`typed_answer`), then compared as text ignoring case for ``category`` and ``yes_no``
    (so ``<18`` and ``≥18`` stay different) and as numbers for ``number`` (``1,200`` is ``1200``).
    An agent answer its question's type does not allow never matches.

    Raises:
        ValueError: the question is ``text``, which is never compared by code.
        AnswerError: ``gold`` is not an answer of the question's type.
    """
    if question.answer_type not in CODED:
        raise ValueError(f"a {question.answer_type} answer is not compared by code")
    want = typed_answer(question, gold)
    try:
        got = typed_answer(question, answer)
    except AnswerError:
        return False
    if question.answer_type == "number":
        return math.isclose(_number(want), _number(got), rel_tol=1e-9)
    return want.casefold() == got.casefold()


def extraction_scores(gold: GoldAnswers, answers: Sequence[AgentAnswer]) -> ExtractionScores:
    """Score ``answers`` against ``gold``, over the papers and questions the table gives.

    An answer for a paper or question the table does not give is ignored.
    """
    by: Mapping[tuple[str, str], AgentAnswer] = {(a.key, a.question): a for a in answers}
    counts = {q: QuestionScores(kind=k).model_dump() for q, k in gold.kinds.items()}
    asked = gold.questions
    wrong: list[WrongAnswer] = []
    judge: list[JudgeItem] = []
    for paper, review in gold.papers.items():
        for q, kind in gold.kinds.items():
            got = by.get((paper, q))
            answered = got is not None and got.found
            if kind not in CODED:
                counts[q]["to_judge" if answered else "missing"] += 1
                judge.append(
                    JudgeItem(
                        key=paper,
                        question=q,
                        gold=review[q],
                        answer=got.answer if got and answered else None,
                        quote=got.quote if got and answered else None,
                    )
                )
            elif got is None or not answered:
                counts[q]["missing"] += 1
            elif same_answer(asked[q], review[q], got.answer):
                counts[q]["correct"] += 1
            else:
                counts[q]["wrong"] += 1
                wrong.append(
                    WrongAnswer(
                        key=paper, question=q, gold=review[q], answer=got.answer, quote=got.quote
                    )
                )
    coded = [c for c in counts.values() if c["kind"] in CODED]
    right = sum(c["correct"] for c in coded)
    total = sum(c["correct"] + c["wrong"] + c["missing"] for c in coded)
    return ExtractionScores(
        papers=len(gold.papers),
        per_question={q: QuestionScores(**c) for q, c in counts.items()},
        coded_elements=total,
        coded_accuracy=round(right / total, 3) if total else None,
        coded_ci95=wilson(right, total),
        wrong=tuple(wrong),
        judge=tuple(judge),
    )


def quote_scores(answers: Sequence[AgentAnswer]) -> QuoteScores:
    """Count the quote checks of the found answers among ``answers``."""
    found = [a for a in answers if a.found]
    n = {
        c: sum(a.quote_check == c for a in found)
        for c in ("exact", "fuzzy", "wrong_page", "not_found")
    }
    unchecked = sum(a.quote_check is None for a in found)
    return QuoteScores(
        found_answers=len(found),
        exact=n["exact"],
        fuzzy=n["fuzzy"],
        wrong_page=n["wrong_page"],
        not_found=n["not_found"],
        unchecked=unchecked,
        verified_rate=round((n["exact"] + n["fuzzy"]) / len(found), 3) if found else None,
        not_found_rate=round(n["not_found"] / len(found), 3) if found else None,
    )
