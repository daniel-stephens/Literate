"""The head-to-head eval's extraction scores (SPEC §6, #944, part 2 of #716).

A review's extraction table is its answer key's ``extraction.yaml`` (``eval/headtohead/README.md``):
for each included paper, the review's answer to each scored question. The agent's answers are
compared with it by code where the question's type allows (``category``, ``yes_no``, ``number``).
A free-text answer is not scored here: it becomes a :class:`JudgeItem` for the independent judge
(part 3). Quote checks are counted over every found answer.

Pure functions: nothing here calls a model or writes a file.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from literate.core.models import QuoteCheck
from literate.core.protocol import AnswerType, protocol_from_yaml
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
    questions: tuple[str, ...]
    """The question ids scored, in the order reported."""
    papers: dict[str, dict[str, str]]


class GoldAnswers(BaseModel):
    """A loaded extraction table, each scored question with its type from the key's protocol."""

    model_config = ConfigDict(frozen=True)

    source: str
    licence: str
    kinds: dict[str, AnswerType]
    """Each scored question id and its answer type, in the order of the file."""
    papers: dict[str, dict[str, str]]


def load_gold_answers(key_dir: Path, key: AnswerKey) -> GoldAnswers | None:
    """The extraction table of ``key``, or ``None`` when its folder has no ``extraction.yaml``.

    Raises:
        EvalError: the file cannot be read or is not valid, names a question the protocol does not
            have, a paper the key does not list or did not include, or leaves a scored answer out.
    """
    path = key_dir / EXTRACTION_FILE
    if not path.exists():
        return None
    try:
        listed = ExtractionFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise EvalError(f"cannot read the extraction table {path}: {exc}") from exc
    types = {q.id: q.answer_type for q in protocol_from_yaml(key.protocol).questions}
    unknown = [q for q in listed.questions if q not in types]
    if unknown:
        raise EvalError(f"{path}: the protocol has no question {', '.join(unknown)}")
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
    return GoldAnswers(
        source=listed.source,
        licence=listed.licence,
        kinds={q: types[q] for q in listed.questions},
        papers=listed.papers,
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


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())


def _number(text: str) -> float | None:
    """The single number in ``text`` (commas in thousands allowed), or ``None``."""
    found = re.findall(r"-?\d+(?:\.\d+)?", text.replace(",", ""))
    return float(found[0]) if len(found) == 1 else None


def same_answer(kind: AnswerType, gold: str, answer: str) -> bool:
    """Whether a coded answer is the review's: the same words ignoring case and punctuation for
    ``category`` and ``yes_no``, the same number for ``number`` (a text holding more than one
    number never matches).

    Raises:
        ValueError: ``kind`` is ``text``, which is never compared by code.
    """
    if kind not in CODED:
        raise ValueError(f"a {kind} answer is not compared by code")
    if kind == "number":
        want, got = _number(gold), _number(answer)
        return want is not None and got is not None and math.isclose(want, got, rel_tol=1e-9)
    return _plain(gold) == _plain(answer)


def extraction_scores(gold: GoldAnswers, answers: Sequence[AgentAnswer]) -> ExtractionScores:
    """Score ``answers`` against ``gold``, over the papers and questions the table gives.

    An answer for a paper or question the table does not give is ignored.
    """
    by: Mapping[tuple[str, str], AgentAnswer] = {(a.key, a.question): a for a in answers}
    counts = {q: QuestionScores(kind=k).model_dump() for q, k in gold.kinds.items()}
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
            elif same_answer(kind, review[q], got.answer):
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
