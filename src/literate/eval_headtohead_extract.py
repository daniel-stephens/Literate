"""The head-to-head eval's extraction scores (SPEC §6, #944, part 2 of #716).

A review's extraction table is its answer key's ``extraction.yaml`` (``eval/headtohead/README.md``):
for each included paper, the review's answer to each scored question. Each review answer is held
to its question's type as the agent's answers are (``typed_answer``), so the two are compared in
the same canonical form, by code where the type allows (``category``, ``yes_no``, ``number``).
A free-text answer is not scored here: it becomes a :class:`JudgeItem` for the independent judge
(part 3). Quote checks are counted over every found answer.

The scores are pure functions. :func:`run_extract` runs the app on the review's included papers
(a scoping project: scoping, upload, title/abstract, review, synthesis) and scores what it answered.
"""

from __future__ import annotations

import math
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.core.answers import (
    AnswerError,
    answer_checks_due,
    latest_agent_answers,
    review_calibration_sample,
    typed_answer,
)
from literate.core.cost_estimate import HIGH_FACTOR, LOW_FACTOR, RUNS, estimate_run
from literate.core.flow import ProjectFlow
from literate.core.machine import auto_approve_enabled
from literate.core.models import PaperRecord, QuoteCheck
from literate.core.paths import InvalidNameError, validate_slug
from literate.core.protocol import AnswerType, Question, protocol_from_yaml
from literate.eval_features import DEFAULT_MODEL, EstimateCheck, inside
from literate.eval_headtohead import (
    ATTEMPTS,
    DEFAULT_MAX_USD,
    AnswerKey,
    _check,
    _Driver,
    load_key,
    wilson,
)
from literate.evaluation import (
    AUTO,
    STAND_IN,
    EvalError,
    RuntimeFactory,
    _verify_papers,
    paper_id_for,
)
from literate.runtime.cost import CostTracker, budget_from_env
from literate.stages.review import run_review
from literate.stages.synthesis import SynthesisOutcome, run_synthesis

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


# --- the extract mode: running the app on the review's included papers (#926) ---------------


class ExtractResult(BaseModel):
    """``literate eval-headtohead extract``: what the run did and how its answers score."""

    model_config = ConfigDict(frozen=True)

    mode: str = "extract"
    slug: str
    review: str
    source: str
    licence: str
    extraction_source: str | None = None
    extraction_licence: str | None = None
    """The extraction table's attribution: the result copies its answers (``wrong``, ``judge``)."""
    model: str
    runtime: str
    papers: int
    """The key's included papers, the ones the scoping project reviews."""
    papers_answered: int = 0
    """Papers the review agent answered; when the review did not complete, the extraction scores
    are over these papers only, so a run stopped part-way is not scored as missing the rest."""
    max_usd: float
    estimate_low_usd: float
    estimate_high_usd: float
    cost_estimate: tuple[EstimateCheck, ...]
    reached: str
    stopped: str | None = None
    extraction: ExtractionScores | None = None
    """``None`` when the key has no ``extraction.yaml`` or the review step gave no answers."""
    quotes: QuoteScores | None = None
    answers: tuple[AgentAnswer, ...] = ()
    synthesis: SynthesisOutcome | None = None
    report: str | None = None
    """The synthesis report's text (Markdown), kept for the judge (#927)."""
    total_cost_usd: float = 0.0
    wall_seconds: float = 0.0


def _extract_estimates(
    key: AnswerKey, ids: Sequence[str], runtime_for: RuntimeFactory, model: str
) -> tuple[tuple[EstimateCheck, ...], str]:
    """The estimates of scoping, title/abstract, review (every paper, at the run kind's default
    size) and synthesis, on a throwaway project; and the runtime's name."""
    with tempfile.TemporaryDirectory() as scratch:
        flow = ProjectFlow.create(Path(scratch), "estimate", "Estimate", "scoping")
        for pid, paper in zip(ids, key.papers, strict=True):
            flow.store.write_paper(PaperRecord(id=pid, title=paper.title, source="upload"))
        tracker = CostTracker(flow.store)
        runtime = getattr(runtime_for(tracker), "name", "unknown")
        out = []
        for run in ("scoping", "filter", "synthesis"):
            e = estimate_run(flow.store, run, tracker, runtime=runtime, model=model)
            row = e.estimates[0]
            out.append(_check(run, e.items, e.source, row.low_usd, row.high_usd))
        kind = RUNS["review"]
        cost = len(ids) * tracker.cost_of(model, kind.tokens_in, kind.tokens_out)
        low, high = round(cost * LOW_FACTOR, 6), round(cost * HIGH_FACTOR, 6)
        out.insert(2, _check("review", len(ids), "defaults", low, high))
    return tuple(out), runtime


class _ExtractDriver(_Driver):
    """The screen driver's scoping, upload and title/abstract steps, then review and synthesis
    (ported from the working h2h script's ``extract`` mode)."""

    synthesis_outcome: SynthesisOutcome | None = None

    def review(self) -> None:
        """The review agent answers; the stand-in verifies what the app asks a person to (the
        calibration sample, then failed quotes); the stage is approved."""
        flow, o = self.flow, None
        for _ in range(ATTEMPTS):
            o = run_review(flow, self.runtime, self.tracker, model=self.model)
            if o.stop_reason == "needs_verification":
                _verify_papers(flow, set(o.missing))
                continue
            if o.ok or o.stop_reason == "budget":
                break
        if o is None or not o.ok:
            why = "no run" if o is None else f"{o.stop_reason}: {o.reason or ''}"
            raise EvalError(f"the review did not complete: {why}")
        _verify_papers(flow, set(review_calibration_sample(flow.store)))
        for paper, question in answer_checks_due(flow.store):
            flow.verify(paper, question, by=STAND_IN)
        flow.approve("review", by=STAND_IN)  # a person checked the failed quotes

    def synthesis(self) -> None:
        """The synthesis agent writes the report (one call, as estimated: never per question);
        retried unless the budget stopped it; the stage is approved."""
        for _ in range(ATTEMPTS):
            o = run_synthesis(
                self.flow, self.runtime, self.tracker, model=self.model, per_question=False
            )
            self.synthesis_outcome = o
            if o.ok or o.stop_reason == "budget":
                break
        if not o.ok:
            raise EvalError(f"the synthesis did not complete: {o.stop_reason}: {o.reason or ''}")
        self.flow.approve("synthesis", by=AUTO)

    def answers(self) -> list[AgentAnswer]:
        """The review agent's latest answers, by the key's paper keys."""
        latest = latest_agent_answers(self.flow.store)
        return [
            AgentAnswer(
                key=self.by_id[pid].key,
                question=q,
                found=a.found,
                answer=a.answer,
                quote=a.quote,
                quote_check=a.quote_check,
            )
            for pid, qs in latest.items()
            if pid in self.by_id
            for q, a in sorted(qs.items())
        ]


def run_extract(
    root: Path,
    key_dir: Path,
    papers_dir: Path,
    runtime_for: RuntimeFactory,
    *,
    slug: str = "eval-headtohead-extract",
    model: str = DEFAULT_MODEL,
    max_usd: float = DEFAULT_MAX_USD,
    preflight: Callable[[], None] | None = None,
) -> ExtractResult:
    """Run the ``extract`` mode in the new scoping project ``slug``: scoping on the review's
    question with its protocol adopted, the included papers uploaded and kept at title/abstract
    by the stand-in, the review agent's answers, and the synthesis report. The answers are
    scored against ``extraction.yaml`` when the key has one.

    A failed step stops the run; the result scores the answers given up to there and says where
    it stopped.

    Raises:
        EvalError: auto-approval is off, the slug is bad or taken, the key, its extraction table
            or a PDF is wrong, the key includes no paper, or the estimate's high end is above
            ``max_usd``; nothing is written.
    """
    if not auto_approve_enabled():
        raise EvalError("the eval approves as 'auto': set LITERATE_AUTO_APPROVE=1")
    try:
        validate_slug(slug)
    except InvalidNameError as exc:
        raise EvalError(f"bad project slug: {exc}") from exc
    if (root / slug).exists():
        raise EvalError(f"project {slug} exists; the eval never overwrites")
    full = load_key(key_dir, papers_dir)
    gold = load_gold_answers(key_dir, full)
    chosen = [i for i, p in enumerate(full.papers) if p.decision == "include"]
    if not chosen:
        raise EvalError(f"the key {full.name} includes no paper")
    key = full.model_copy(
        update={
            "papers": tuple(full.papers[i] for i in chosen),
            "files": tuple(full.files[i] for i in chosen),
        }
    )
    ids = [paper_id_for(f) for f in key.files]
    if len(set(ids)) != len(ids):
        raise EvalError("two papers of the key are the same PDF")
    if preflight is not None:
        preflight()
    estimates, runtime_name = _extract_estimates(key, ids, runtime_for, model)
    low = round(sum(e.low_usd for e in estimates), 6)
    high = round(sum(e.high_usd for e in estimates), 6)
    if high > max_usd + 1e-9:
        raise EvalError(f"the estimate is ${low:.2f}-${high:.2f}, above --max-usd ${max_usd:.2f}")
    started = time.perf_counter()
    flow = ProjectFlow.create(root, slug, f"Head to head: {key.name}", "scoping")
    tracker = CostTracker(flow.store, budget_usd=budget_from_env())
    driver = _ExtractDriver(flow, tracker, runtime_for(tracker), key, ids, model)
    stopped = None
    spent: dict[str, float] = {}
    rows = {"scoping": "scoping", "title_abstract": "filter", "review": "review"}
    rows["synthesis"] = "synthesis"
    steps = (driver.scoping, driver.gather, driver.title_abstract, driver.review, driver.synthesis)
    for step in steps:
        before = tracker.spent_usd
        try:
            step()
        except Exception as exc:  # recorded as the reason the run stopped
            stopped = f"{step.__name__}: {type(exc).__name__}: {exc}"
        finally:
            if (row := rows.get(step.__name__)) is not None:
                spent[row] = round(tracker.spent_usd - before, 6)
        if stopped is not None:
            break
    estimates = tuple(
        e.model_copy(update={"spent_usd": s, "inside": inside(s, e.low_usd, e.high_usd)})
        for e in estimates
        if (s := spent.get(e.run)) is not None
    )
    answers = driver.answers()
    answered = {a.key for a in answers}
    if gold is not None and flow.machine.current_checkpoint == "review":  # stopped in review
        gold = gold.model_copy(
            update={"papers": {k: v for k, v in gold.papers.items() if k in answered}}
        )
    latest = flow.store.read_latest("report")
    return ExtractResult(
        slug=slug,
        review=key.name,
        source=key.source,
        licence=key.licence,
        extraction_source=gold.source if gold is not None else None,
        extraction_licence=gold.licence if gold is not None else None,
        model=model,
        runtime=runtime_name,
        papers=len(key.papers),
        papers_answered=len(answered),
        max_usd=max_usd,
        estimate_low_usd=low,
        estimate_high_usd=high,
        cost_estimate=estimates,
        reached=flow.machine.current_checkpoint,
        stopped=stopped,
        extraction=extraction_scores(gold, answers)
        if gold is not None and gold.papers and answers
        else None,
        quotes=quote_scores(answers) if answers else None,
        answers=tuple(answers),
        synthesis=driver.synthesis_outcome,
        report=latest[1] if latest is not None else None,
        total_cost_usd=round(tracker.spent_usd, 6),
        wall_seconds=round(time.perf_counter() - started, 3),
    )
