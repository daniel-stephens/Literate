"""The review agent's answers for one paper, checked against the protocol (SPEC §3.8 review).

The agent answers every question of the adopted protocol once (:data:`REVIEW_OUTPUT_SCHEMA`): a
found answer with a verbatim quote and its page, or ``found: false`` when the paper does not report
it. :func:`answers_from_output` checks the ids, the quote and page of every found answer, and each
answer against its question's ``answer_type``; the quote check itself runs in the stage.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict

from literate.core.decisions import is_person, require_person
from literate.core.fulltext import review_papers
from literate.core.models import Answer, Event, PageText, utcnow
from literate.core.protocol import MAX_QUESTIONS, Protocol, Question, protocol_from_yaml
from literate.core.quotes import check_quote
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.core.versions import question_versions, review_base, review_bases, review_versions

REVIEW = "review"
REVIEW_AGENT = "review-agent"
"""The ``by`` on the review agent's answers."""
MAX_ANSWER = 2000
MAX_QUOTE = 1000
MAX_NUMBER = 10**18
"""The largest size of a number given as a JSON number: beyond it the answer would be stored as a
very long text that no length rule checked."""
NOT_REPORTED = "not reported"
"""The answer text of a question the paper does not report."""
_ERROR_CHARS = 300
_NUMBER = re.compile(r"[-+]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?")
"""A plain number: ``128000``, ``128,000``, ``-0.5``; no ``1e5``, ``1_000``, ``inf`` or units."""


class AnswerError(ValueError):
    """Agent output that is not one valid answer per protocol question."""


ONE_ANSWER_EACH = (
    "give exactly one entry for each question. When the paper reports several values for a "
    "question, give the single value the question asks for; only for a question answered in "
    "free text may several be put together in its one answer. One quote for each entry"
)
"""What a turn with too many or too few answers is told (#747): a model given a paper that reports
several values tended to send one entry per value, and the bare count did not say what to do."""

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
                    "answer": {"type": ["string", "number"], "maxLength": MAX_ANSWER},
                    "quote": {"type": "string", "maxLength": MAX_QUOTE},
                    "page": {"type": "integer", "minimum": 1, "maximum": 10_000},
                },
                "required": ["question_id", "found"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["answers"],
    "additionalProperties": False,
}
"""What the review agent submits for one paper: one entry per question.

``answer`` may be a JSON number, which the rules allow only for a ``number`` question and which is
stored as its text; a ``found: false`` entry may leave ``answer`` out (H8-9)."""


YES_NO_PATTERN = r"^\s*(?i:yes|no)\s*$"
NUMBER_PATTERN = r"^\s*[-+]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?\s*$"
""":data:`_NUMBER` with optional spaces around it, as :func:`typed_answer` accepts."""
_NOT_BLANK = r"\S"


def review_output_rules(protocol: Protocol) -> dict[str, Any]:
    """The review stage's own rules for one paper's output, as a JSON schema (``output_rules``).

    The runtime checks them after :data:`REVIEW_OUTPUT_SCHEMA`, so a breach gets a correction turn
    instead of failing the paper (H6-1b): exactly one entry per protocol question, ids from the
    protocol, and for a found answer a non-blank answer, quote and page, with the answer of a
    ``category`` question one of its categories, of a ``yes_no`` question yes or no, of a
    ``number`` question a plain number (a JSON number or its text) and of any other question text.
    A ``found: false`` entry's answer is not checked and may be left out (except that no number
    anywhere may be NaN or infinite: the runtime refuses those before any rule).
    :func:`answers_from_output` stays the final check.
    """
    found = {"properties": {"found": {"const": True}}, "required": ["found"]}
    rules: list[dict[str, Any]] = [
        {
            "if": found,
            "then": {
                "required": ["answer", "quote", "page"],
                "properties": {
                    "answer": {"pattern": _NOT_BLANK},
                    "quote": {"pattern": _NOT_BLANK},
                },
            },
        }
    ]
    for question in protocol.extract_questions:
        answer = _answer_rule(question)
        rules.append(
            {
                "if": {
                    "properties": {
                        "question_id": {"const": question.id},
                        "found": {"const": True},
                    },
                    "required": ["question_id", "found"],
                },
                "then": {"properties": {"answer": answer}},
            }
        )
    count = len(protocol.extract_questions)
    return {
        "type": "object",
        "properties": {
            "answers": {
                "type": "array",
                "minItems": count,
                "maxItems": count,
                "$comment": ONE_ANSWER_EACH,
                # with the exact count, an entry for every question rules out a repeated one:
                # Q1, Q1, Q2, Q3 of four has the right count and no entry for Q4 (#747)
                "allOf": [
                    {
                        "contains": {
                            "$comment": f"has no entry for {q.id}; {ONE_ANSWER_EACH}",
                            "properties": {"question_id": {"const": q.id}},
                            "required": ["question_id"],
                        }
                    }
                    for q in protocol.extract_questions
                ],
                "items": {
                    "properties": {
                        "question_id": {"enum": [q.id for q in protocol.extract_questions]}
                    },
                    "allOf": rules,
                },
            },
        },
    }


def _answer_rule(question: Question) -> dict[str, Any]:
    if question.answer_type == "category":
        return {"enum": list(question.categories)}
    if question.answer_type == "yes_no":
        return {"type": "string", "pattern": YES_NO_PATTERN}
    if question.answer_type == "number":
        # a JSON number passes within the bound (no ``maxLength`` holds a number, #435); its text
        # is checked later
        return {
            "if": {"type": "number"},
            "then": {"minimum": -MAX_NUMBER, "maximum": MAX_NUMBER},
            "else": {"pattern": NUMBER_PATTERN},
        }
    return {"type": "string"}


@dataclass(frozen=True)
class DraftAnswer:
    """One checked answer before its quote check: ``quote`` and ``page`` are set when found."""

    question_id: str
    found: bool
    answer: str
    quote: str | None
    page: int | None


def answers_from_output(
    output: Any, protocol: Protocol, schema: dict[str, Any] | None = None
) -> list[DraftAnswer]:
    """The agent's answers, one per protocol question, in protocol order.

    ``schema`` is the schema the output was asked for when that is not
    :data:`REVIEW_OUTPUT_SCHEMA` (the repair run's lets an overlong quote through, #656).

    Raises:
        AnswerError: the output breaks the schema; a question is missing, unknown or repeated; a
            found answer has no quote or page, or breaks its question's type.
    """
    try:
        jsonschema.validate(output, REVIEW_OUTPUT_SCHEMA if schema is None else schema)
    except jsonschema.ValidationError as exc:
        raise AnswerError(f"invalid review output: {_short(exc)}") from exc
    questions = {q.id: q for q in protocol.extract_questions}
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
    if "answer" not in raw:
        raise AnswerError(f"{question.id}: a found answer needs an answer")
    return DraftAnswer(
        question.id, True, typed_answer(question, _answer_text(question, raw)), quote, page
    )


def _answer_text(question: Question, raw: dict[str, Any]) -> str:
    """The agent's answer as text: a JSON number is allowed for a ``number`` question only."""
    answer = raw["answer"]
    if isinstance(answer, str):
        return answer
    if question.answer_type != "number":
        raise AnswerError(f"{question.id}: a {question.answer_type} answer is text, not {answer!r}")
    # 1e-05 -> 0.00001, never an exponent
    text = format(Decimal(repr(answer)), "f") if isinstance(answer, float) else str(answer)
    if len(text) > MAX_ANSWER:  # no ``maxLength`` holds a JSON number (#435)
        raise AnswerError(f"{question.id}: the number is longer than {MAX_ANSWER} characters")
    return text


def typed_answer(question: Question, answer: str) -> str:
    """``answer`` checked against the question's type, in its stored form.

    Raises:
        AnswerError: blank, or not a ``yes``/``no``, a plain number (:data:`_NUMBER`), or one of
            the categories.
    """
    text = " ".join(answer.split())
    if not text:
        raise AnswerError(f"{question.id}: the answer must not be blank")
    if question.answer_type == "yes_no":
        if text.lower() not in ("yes", "no"):
            raise AnswerError(f"{question.id}: a yes_no answer is yes or no, not {text[:40]!r}")
        return text.lower()
    if question.answer_type == "number":
        if not _NUMBER.fullmatch(text):
            raise AnswerError(
                f"{question.id}: a number answer is digits with an optional sign, thousands "
                f"commas and decimal point (e.g. 128,000 or 0.5), not {text[:40]!r}"
            )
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


def latest_agent_answers(store: Store) -> dict[str, dict[str, Answer]]:
    """Each paper's current agent answers, by paper id and question id.

    Current means by :data:`REVIEW_AGENT`, for the adopted protocol version, and recorded after the
    latest send-back of ``review`` (a send-back asks for new answers). The newest one wins.
    """
    versions = question_versions(store)
    sent_back = [
        e.time for e in store.read("events") if e.kind == "stage.send_back" and e.stage == REVIEW
    ]
    since = sent_back[-1] if sent_back else None
    current: dict[str, dict[str, Answer]] = {}
    for answer in store.read("answers"):
        if (
            answer.by == REVIEW_AGENT
            and answer.protocol_version in versions.get(answer.question_id, ())
            and (since is None or answer.time > since)
        ):
            current.setdefault(answer.paper_id, {})[answer.question_id] = answer
    return current


def current_answers(store: Store) -> list[Answer]:
    """The current agent answers (:func:`latest_agent_answers`) of the included papers only."""
    included = set(review_papers(store))
    return [
        a
        for paper, answers in latest_agent_answers(store).items()
        if paper in included
        for a in answers.values()
    ]


def answered_papers(store: Store, protocol: Protocol, *, agent_only: bool = False) -> set[str]:
    """Papers whose every question of ``protocol`` has a current agent answer or a person's.

    A person's answer settles its question (it is the final answer, :func:`final_answers`), so a
    paper a person answered needs no agent run (H8-9), except on the calibration sample, where
    :func:`~literate.stages.review.run_review` still asks the agent so its answers can be compared.
    With ``agent_only``, only the agent's current answers count.
    """
    wanted = {q.id for q in protocol.extract_questions}
    agent = latest_agent_answers(store)
    human = {} if agent_only else latest_human_answers(store)
    return {
        p
        for p in agent.keys() | human.keys()
        if wanted <= agent.get(p, {}).keys() | human.get(p, {}).keys()
    }


def latest_human_answers(store: Store) -> dict[str, dict[str, Answer]]:
    """Each paper's newest answers by a person, by paper id and question id.

    For the adopted protocol version; a send-back of ``review`` does not void them.
    """
    versions = question_versions(store)
    current: dict[str, dict[str, Answer]] = {}
    for answer in store.read("answers"):
        if answer.protocol_version in versions.get(answer.question_id, ()) and is_person(answer.by):
            current.setdefault(answer.paper_id, {})[answer.question_id] = answer
    return current


class FinalAnswer(BaseModel):
    """An answer as it stands: a person's if any, else the agent's current one."""

    model_config = ConfigDict(frozen=True)

    answer: Answer
    source: Literal["person", "agent"]


def final_answers(store: Store) -> dict[str, dict[str, FinalAnswer]]:
    """Each included paper's final answer per question, in library and protocol order.

    Questions with neither a person's nor an agent's answer are left out.
    """
    questions = adopted_questions(store)
    agent = latest_agent_answers(store)
    human = latest_human_answers(store)
    final: dict[str, dict[str, FinalAnswer]] = {}
    for paper in review_papers(store):
        row: dict[str, FinalAnswer] = {}
        for qid in questions:
            if qid in human.get(paper, {}):
                row[qid] = FinalAnswer(answer=human[paper][qid], source="person")
            elif qid in agent.get(paper, {}):
                row[qid] = FinalAnswer(answer=agent[paper][qid], source="agent")
        if row:
            final[paper] = row
    return final


def adopted_questions(store: Store) -> list[str]:
    """The ids of the adopted protocol's extract questions (the ones answered per paper), in
    order; none before scoping is approved."""
    version = store.meta.protocol_version
    return [q.id for q in _protocol(store, version).extract_questions] if version >= 1 else []


def human_answer(
    store: Store,
    protocol: Protocol,
    paper_id: str,
    question_id: str,
    *,
    found: bool,
    answer: str,
    quote: str | None,
    page: int | None,
    by: str,
) -> Answer:
    """A person's own answer, checked like the agent's and quote-checked against the pages.

    Raises:
        DecisionError: ``by`` is not a person's id.
        AnswerError: the paper is not included, the question is not in ``protocol``, the answer
            breaks its type, or a found answer has no quote or page.
    """
    require_person(by)
    if paper_id not in review_papers(store):
        raise AnswerError(f"{paper_id} is not an included paper")
    questions = {q.id: q for q in protocol.extract_questions}
    if any(q.id == question_id for q in protocol.gap_questions):
        raise AnswerError(
            f"{question_id} is a gap question: synthesis answers it across the papers"
        )
    if question_id not in questions:
        raise AnswerError(
            f"{question_id} is not a question of protocol v{store.meta.protocol_version}"
        )
    if not found:
        return Answer(
            paper_id=paper_id,
            question_id=question_id,
            answer=NOT_REPORTED,
            found=False,
            by=by,
            verified_by=by,
            protocol_version=store.meta.protocol_version,
        )
    text = typed_answer(questions[question_id], answer)
    cited = " ".join((quote or "").split())
    if not cited or page is None or page < 1:
        raise AnswerError(f"{question_id}: a found answer needs a quote and a page")
    if len(cited) > MAX_QUOTE:
        raise AnswerError(f"{question_id}: the quote is longer than {MAX_QUOTE} characters")
    return Answer(
        paper_id=paper_id,
        question_id=question_id,
        answer=text,
        found=True,
        quote=cited,
        page=page,
        quote_check=check_quote(cited, _pages(store, paper_id), page).check,
        by=by,
        verified_by=by,
        protocol_version=store.meta.protocol_version,
    )


def verification(answer: Answer, by: str, version: int) -> Answer:
    """A person's answer confirming the agent's ``answer`` as it is, recorded under ``version``
    (the protocol in force): the agent's answer may carry over from an earlier version, but the
    person checked it now, so the check belongs to this version's line (#327).

    Raises:
        DecisionError: ``by`` is not a person's id.
        AnswerError: ``answer`` is not the agent's.
    """
    require_person(by)
    if answer.by != REVIEW_AGENT:
        raise AnswerError(
            f"{answer.paper_id} {answer.question_id}: only the agent's answer is verified"
        )
    return answer.model_copy(
        update={"by": by, "verified_by": by, "time": utcnow(), "protocol_version": version}
    )


def _protocol(store: Store, version: int) -> Protocol:
    return protocol_from_yaml(store.read_version("protocol", version))


def _pages(store: Store, paper_id: str) -> list[PageText]:
    try:
        return store.read_pages(paper_id)
    except UnknownRecordError:
        return []


REVIEW_CALIBRATION_DONE = "review_calibration.done"
"""The event a complete review calibration leaves: protocol version, sample, compared, agreement."""
FAILED_CHECKS = ("not_found", "wrong_page")
"""Quote-check results a person must always look at before ``review`` is approved."""


def review_calibration_sample(store: Store) -> list[str]:
    """The first ``max(1, calibration_size // 4)`` included papers with page text, in a seeded
    per-paper order (the agent cannot be calibrated on a paper it cannot read)."""
    seed = f"{store.slug}:review-v{review_base(store)}"
    size = max(1, store.settings.calibration_size // 4)
    ordered = sorted(
        review_papers(store), key=lambda p: hashlib.sha256(f"{seed}:{p}".encode()).hexdigest()
    )
    sample: list[str] = []
    for paper in ordered:  # read pages only until the sample is full
        if len(sample) == size:
            break
        if any(t.text.strip() for t in _pages(store, paper)):
            sample.append(paper)
    return sample


class ReviewCalibration(BaseModel):
    """Agreement between the agent's answers and the people's on the review sample."""

    model_config = ConfigDict(frozen=True)

    sample: tuple[str, ...]
    unchecked: tuple[str, ...]
    """Sample papers with a question the agent answered and no person has answered on this
    sample's line of versions (see :attr:`again`)."""
    unanswered: tuple[str, ...]
    """Sample papers the agent has not answered yet."""
    compared: int
    agreement: float | None
    again: tuple[str, ...] = ()
    """``"paper question"`` pairs on the sample whose person's answer was recorded under a version
    on another line (#268): it still stands as the final answer, but was not given blind on this
    sample, so the person answers it again for the calibration."""

    @property
    def complete(self) -> bool:
        """Every sample paper answered by the agent and checked by a person."""
        return bool(self.sample) and not self.unchecked and not self.unanswered


def same_answer(agent: Answer, person: Answer) -> bool:
    """Whether a person's answer agrees with the agent's: same ``found``, same text (any case)."""

    def key(a: Answer) -> str:
        return " ".join(a.answer.split()).casefold()

    return agent.found == person.found and key(agent) == key(person)


def _given_on_this_sample(
    store: Store, given: dict[str, dict[str, Answer]]
) -> dict[str, dict[str, Answer]]:
    """The people's answers that count for the calibration: one recorded under a version with
    another base (a line of versions that merged into this one) was not blind on this sample, so it
    must be given again (#268)."""
    bases = review_bases(store)
    base = bases.get(store.meta.protocol_version, store.meta.protocol_version)
    return {
        paper: {
            q: a
            for q, a in row.items()
            if bases.get(a.protocol_version, a.protocol_version) == base
        }
        for paper, row in given.items()
    }


def blind_papers(store: Store) -> list[str]:
    """The calibration papers with a question no person has answered yet, while the review is at
    ``review``: the chat does not discuss them, so its reading cannot shape the answers the agent
    is measured against (rule 5). Whether the agent has answered makes no difference. Calibration
    is the review's, not each person's: anyone's answers release a paper.
    """
    version = store.meta.protocol_version
    if version < 1 or store.meta.current_stage != REVIEW:
        return []
    protocol = protocol_from_yaml(store.read_version("protocol", version))
    questions = {q.id for q in protocol.extract_questions}
    human = _given_on_this_sample(store, latest_human_answers(store))
    return [p for p in review_calibration_sample(store) if not questions <= human.get(p, {}).keys()]


def review_calibration_report(store: Store, protocol: Protocol) -> ReviewCalibration:
    """Pair the agent's current answers on the sample with the people's latest answers."""
    sample = review_calibration_sample(store)
    agent = latest_agent_answers(store)
    given = latest_human_answers(store)
    human = _given_on_this_sample(store, given)
    questions = [q.id for q in protocol.extract_questions]
    again = [
        f"{p} {q}"
        for p in sample
        for q in questions
        if q in given.get(p, {}) and q not in human.get(p, {})
    ]
    unanswered = [p for p in sample if not set(questions) <= agent.get(p, {}).keys()]
    unchecked = [
        p for p in sample if p not in unanswered and not set(questions) <= human.get(p, {}).keys()
    ]
    pairs = [
        same_answer(agent[p][q], human[p][q])
        for p in sample
        if p not in unanswered and p not in unchecked
        for q in questions
    ]
    return ReviewCalibration(
        sample=tuple(sample),
        unchecked=tuple(unchecked),
        unanswered=tuple(unanswered),
        compared=len(pairs),
        agreement=(sum(pairs) / len(pairs)) if pairs else None,
        again=tuple(again),
    )


def record_review_calibration(store: Store, protocol: Protocol) -> ReviewCalibration:
    """Append ``review_calibration.done`` once per protocol version and send-back, if complete."""
    report = review_calibration_report(store, protocol)
    if not report.complete:
        return report
    version = store.meta.protocol_version
    versions = review_versions(store)
    sent_back = [
        e.time for e in store.read("events") if e.kind == "stage.send_back" and e.stage == REVIEW
    ]
    since = sent_back[-1] if sent_back else None
    for event in store.read("events"):
        if (
            event.kind == REVIEW_CALIBRATION_DONE
            and event.data.get("protocol_version") in versions
            and (since is None or event.time > since)
        ):
            return report
    store.append(
        "events",
        Event(
            kind=REVIEW_CALIBRATION_DONE,
            stage=REVIEW,
            by=REVIEW_AGENT,
            data={
                "protocol_version": version,
                "sample": list(report.sample),
                "compared": report.compared,
                "agreement": report.agreement,
            },
        ),
    )
    return report


def answer_checks_due(store: Store) -> list[tuple[str, str]]:
    """``(paper, question)`` whose final answer is the agent's and needs a person's check.

    Always a failed quote check (:data:`FAILED_CHECKS`); every agent answer when the bundle's
    ``human_checks`` is ``all``.
    """
    every = store.settings.checks.mode == "all"
    return [
        (paper, qid)
        for paper, by_question in final_answers(store).items()
        for qid, item in by_question.items()
        if item.source == "agent" and (every or item.answer.quote_check in FAILED_CHECKS)
    ]


class ReviewOpen(BaseModel):
    """What keeps ``review`` from being approved, as the gate works it out (#966): the progress
    route (#965) reads the same lists, so the strip and Approve cannot disagree."""

    model_config = ConfigDict(frozen=True)

    unanswered: tuple[str, ...]
    """Papers the review reads without a final answer to every question, in library order."""
    calibration_incomplete: bool
    """Some final answer is the agent's and the calibration is not complete (an empty sample
    included): the gate refuses on this, not on :attr:`calibration` having entries."""
    calibration: tuple[str, ...]
    """Sample papers still waiting for the calibration (the agent's answer, or a person's check),
    when :attr:`calibration_incomplete`; else empty."""
    calibration_unchecked: tuple[str, ...]
    """The part of :attr:`calibration` the agent has answered, waiting for a person's check."""
    due: tuple[tuple[str, str], ...]
    """``(paper, question)`` answers that need a person's check (:func:`answer_checks_due`)."""

    def papers_to_check(self) -> list[str]:
        """The papers with an agent answer a person still has to check, calibration first, each
        once; sample papers still waiting for the agent's answer are not among them."""
        return list(dict.fromkeys([*self.calibration_unchecked, *(p for p, _ in self.due)]))


def review_open(store: Store) -> ReviewOpen:
    """The lists ``review``'s approval gate refuses on, under the adopted protocol.

    Raises:
        UnknownRecordError: no protocol is adopted yet (the gate never asks then).
    """
    protocol = _protocol(store, store.meta.protocol_version)
    questions = {q.id for q in protocol.extract_questions}
    final = final_answers(store)
    unanswered = tuple(p for p in review_papers(store) if not questions <= final.get(p, {}).keys())
    incomplete = False
    calibration: tuple[str, ...] = ()
    unchecked: tuple[str, ...] = ()
    if any(item.source == "agent" for row in final.values() for item in row.values()):
        report = review_calibration_report(store, protocol)
        if not report.complete:
            incomplete = True
            calibration, unchecked = (*report.unanswered, *report.unchecked), report.unchecked
    return ReviewOpen(
        unanswered=unanswered,
        calibration_incomplete=incomplete,
        calibration=calibration,
        calibration_unchecked=unchecked,
        due=tuple(answer_checks_due(store)),
    )
