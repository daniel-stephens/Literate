"""The review protocol: question set, inclusion/exclusion criteria and review-type recommendation.

The scoping stage drafts it (SPEC §3.8) and the store keeps every version as
``protocol/questions.vNNN.yaml`` (§3.1). This module defines the typed document, its YAML form, the
JSON schema the scoping agent's output must satisfy, and importing a user's question list, which
is merged with the agent's draft rather than replacing it (see DECISIONS). Ids (``RQ1``, ``Q1``,
``I1``, ``E1``) are assigned here, never by the agent, so they are unique and stable within a
version.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Annotated, Any, Literal, get_args

import jsonschema
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from literate.core.review_types import REVIEW_TYPES, ReviewType

AnswerType = Literal["text", "yes_no", "number", "category"]
ANSWER_TYPES: tuple[str, ...] = get_args(AnswerType)
QuestionKind = Literal["extract", "gap"]
"""``extract``: answered for every included paper (review). ``gap``: answered across the papers
in synthesis, as text."""
QUESTION_KINDS: tuple[str, ...] = get_args(QuestionKind)

MAX_TEXT = 1000
"""Longest review question, question, criterion, reason or clarifying question, in characters."""
MAX_QUESTIONS = 50
"""Most questions the agent may draft, and most a user's list may hold."""
MAX_CRITERIA = 20
MAX_RESEARCH_QUESTIONS = 10
MAX_CATEGORIES = 20
MAX_CATEGORY = 200
"""Longest category label, in characters."""
MAX_CLARIFYING = 10
MAX_SUGGESTIONS = 10
"""Optional additions the agent may offer with a draft (questions and criteria together)."""
DUPLICATE_RATIO = 0.85
"""Similarity of normalised texts at or above which two questions count as duplicates."""

_ERROR_CHARS = 300
_NOT_BLANK = r"\S"

Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT, pattern=_NOT_BLANK)]
"""Free text in a protocol: at most :data:`MAX_TEXT` characters, not blank."""
Category = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_CATEGORY, pattern=_NOT_BLANK)
]


class ProtocolError(ValueError):
    """A protocol file, agent output or question list that cannot be read as a protocol."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_RQ_ID = r"^RQ[1-9]\d*$"


class ResearchQuestion(_Frozen):
    """One question the review as a whole answers (``RQ1…``); protocol questions serve it."""

    id: str = Field(pattern=_RQ_ID)
    text: Text


class Question(_Frozen):
    """One protocol question: answered for every included paper (``extract``) or across the papers
    in synthesis (``gap``)."""

    id: str = Field(pattern=r"^Q[1-9]\d*$")
    text: Text
    answer_type: AnswerType = "text"
    categories: tuple[Category, ...] = Field(default=(), max_length=MAX_CATEGORIES)
    kind: QuestionKind = "extract"
    serves: tuple[Annotated[str, StringConstraints(pattern=_RQ_ID)], ...] = Field(
        default=(), max_length=MAX_RESEARCH_QUESTIONS
    )
    """The research questions this question helps answer; empty when not yet mapped (a protocol
    from before research questions, a person's imported question, an accepted suggestion)."""
    source: Literal["agent", "user"] = "agent"
    duplicate_of: str | None = Field(default=None, pattern=r"^Q[1-9]\d*$")
    """The user question this agent question repeats, when the merge found one."""

    @model_validator(mode="after")
    def _categories_match_type(self) -> Question:
        # the same rules as the shapes in _QUESTION_SHAPES below; change both together
        if self.answer_type == "category":
            if len(set(self.categories)) < 2 or len(set(self.categories)) != len(self.categories):
                raise ValueError("a category question needs at least two distinct categories")
        elif self.categories:
            raise ValueError(f"a {self.answer_type} question takes no categories")
        if self.kind == "gap" and self.answer_type != "text":
            raise ValueError("a gap question is answered across papers as text")
        if len(set(self.serves)) != len(self.serves):
            raise ValueError(f"{self.id} names a research question twice in serves")
        return self

    @property
    def record_key(self) -> tuple[str, str, tuple[str, ...], str]:
        """What answers to this question depend on: text, answer type, categories and kind.

        Two versions with the same key for a question id share its answers (H1-11a). ``serves``,
        ``source`` and ``duplicate_of`` are not part of it: changing them voids no answer.
        """
        return (self.text, self.answer_type, self.categories, self.kind)


class Criterion(_Frozen):
    """One inclusion (``I…``) or exclusion (``E…``) criterion."""

    id: str = Field(pattern=r"^[IE][1-9]\d*$")
    text: Text


class Outcome(_Frozen):
    """An outcome or finding the review rates the certainty of (H8-6): the key of a certainty
    row and of the summary-of-findings table (PRISMA 2020 items 10a, 15, 22)."""

    id: str = Field(pattern=r"^O[1-9]\d*$")
    name: Text
    description: Text | None = None


class Recommendation(_Frozen):
    """The agent's recommended review type and why."""

    review_type: ReviewType
    reason: Text


class Suggestion(_Frozen):
    """An optional addition the agent offers with a draft; the person adds it with one click.

    Not part of the protocol until accepted (:func:`accept_suggestion`): screening and review use
    only ``questions``, ``inclusion`` and ``exclusion``.
    """

    id: str = Field(pattern=r"^S[1-9]\d*$")
    kind: Literal["question", "inclusion", "exclusion"]
    text: Text
    answer_type: AnswerType = "text"
    categories: tuple[Category, ...] = Field(default=(), max_length=MAX_CATEGORIES)

    @model_validator(mode="after")
    def _shape(self) -> Suggestion:
        if self.kind != "question" and (self.answer_type != "text" or self.categories):
            raise ValueError("a suggested criterion has no answer type or categories")
        if self.kind == "question":
            Question(
                id="Q1", text=self.text, answer_type=self.answer_type, categories=self.categories
            )
        return self


class Protocol(_Frozen):
    """A whole protocol version: what ``questions.vNNN.yaml`` holds."""

    review_question: Text
    research_questions: tuple[ResearchQuestion, ...] = Field(
        default=(), max_length=MAX_RESEARCH_QUESTIONS
    )
    questions: tuple[Question, ...] = Field(min_length=1, max_length=2 * MAX_QUESTIONS)
    inclusion: tuple[Criterion, ...] = Field(default=(), max_length=MAX_CRITERIA)
    exclusion: tuple[Criterion, ...] = Field(default=(), max_length=MAX_CRITERIA)
    recommendation: Recommendation | None = None
    clarifying_questions: tuple[Text, ...] = Field(default=(), max_length=MAX_CLARIFYING)
    suggestions: tuple[Suggestion, ...] = Field(default=(), max_length=MAX_SUGGESTIONS)
    outcomes: tuple[Outcome, ...] = Field(default=(), max_length=MAX_QUESTIONS)
    """The outcomes certainty is rated for (H8-6); empty for a review that rates none."""

    @model_validator(mode="after")
    def _ids_consistent(self) -> Protocol:
        outcome_ids = [o.id for o in self.outcomes]
        if len(set(outcome_ids)) != len(outcome_ids):
            raise ValueError("outcome ids must be unique")
        suggestion_ids = [s.id for s in self.suggestions]
        if len(set(suggestion_ids)) != len(suggestion_ids):
            raise ValueError("suggestion ids must be unique")
        question_ids = [q.id for q in self.questions]
        if len(set(question_ids)) != len(question_ids):
            raise ValueError("question ids must be unique")
        if not any(q.kind == "extract" for q in self.questions):
            raise ValueError("a protocol needs at least one extract question for the review")
        rq_ids = [r.id for r in self.research_questions]
        if len(set(rq_ids)) != len(rq_ids):
            raise ValueError("research question ids must be unique")
        for q in self.questions:
            unknown = [r for r in q.serves if r not in rq_ids]
            if unknown:
                raise ValueError(f"{q.id} serves unknown research question {unknown[0]}")
        for q in self.questions:
            if q.duplicate_of is not None and (
                q.duplicate_of == q.id or q.duplicate_of not in question_ids
            ):
                raise ValueError(
                    f"{q.id} is marked a duplicate of unknown question {q.duplicate_of}"
                )
        for name, prefix, items in (
            ("inclusion", "I", self.inclusion),
            ("exclusion", "E", self.exclusion),
        ):
            ids = [c.id for c in items]
            if len(set(ids)) != len(ids) or any(not i.startswith(prefix) for i in ids):
                raise ValueError(f"{name} criteria need unique ids starting with {prefix}")
        return self

    @property
    def extract_questions(self) -> tuple[Question, ...]:
        """The questions the review answers for every included paper, in order."""
        return tuple(q for q in self.questions if q.kind == "extract")

    @property
    def gap_questions(self) -> tuple[Question, ...]:
        """The questions synthesis answers across the papers, in order."""
        return tuple(q for q in self.questions if q.kind == "gap")


# ---- file form -----------------------------------------------------------------------------------


def protocol_to_yaml(protocol: Protocol) -> str:
    """``protocol`` as YAML, keys in model order; :func:`protocol_from_yaml` reverses it."""
    return yaml.safe_dump(
        protocol.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100
    )


def protocol_from_yaml(text: str) -> Protocol:
    """Parse a protocol file.

    Raises:
        ProtocolError: not YAML, or the content breaks the model (the reason is included).
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProtocolError(f"protocol is not valid YAML: {_short(exc)}") from exc
    return _validate(data, "protocol")


def _validate(data: Any, what: str) -> Protocol:
    try:
        return Protocol.model_validate(data)
    except ValidationError as exc:
        raise ProtocolError(f"invalid {what}: {_short(exc)}") from exc


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"


# ---- the scoping agent's output ------------------------------------------------------------------

_TEXT: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": MAX_TEXT,
    "pattern": _NOT_BLANK,
}

# A suggested question is one of two shapes, so a schema-valid output is always a valid Question: a
# category question with at least two distinct categories, or another type with no categories.
_QUESTION_SHAPES: list[dict[str, Any]] = [
    {
        "type": "object",
        "properties": {
            "text": _TEXT,
            "answer_type": {"type": "string", "enum": ["category"]},
            "categories": {
                "type": "array",
                "minItems": 2,
                "maxItems": MAX_CATEGORIES,
                "uniqueItems": True,
                "items": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_CATEGORY,
                    "pattern": _NOT_BLANK,
                },
            },
        },
        "required": ["text", "answer_type", "categories"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {
            "text": _TEXT,
            "answer_type": {"type": "string", "enum": [t for t in ANSWER_TYPES if t != "category"]},
        },
        "required": ["text", "answer_type"],
        "additionalProperties": False,
    },
]

_SERVES: dict[str, Any] = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_RESEARCH_QUESTIONS,
    "uniqueItems": True,
    "items": {"type": "string", "enum": [f"RQ{n}" for n in range(1, MAX_RESEARCH_QUESTIONS + 1)]},
}


def _drafted(shape: dict[str, Any], kinds: list[str]) -> dict[str, Any]:
    """``shape`` as a drafted question: it also names its kind and the research questions it
    serves."""
    return {
        **shape,
        "properties": {
            **shape["properties"],
            "kind": {"type": "string", "enum": kinds},
            "serves": _SERVES,
        },
        "required": [*shape["required"], "kind", "serves"],
    }


# A drafted question: a category or other-typed question to extract, or a text question for a gap.
_DRAFTED_SHAPES: list[dict[str, Any]] = [
    _drafted(_QUESTION_SHAPES[0], ["extract"]),
    _drafted(_QUESTION_SHAPES[1], ["extract"]),
    _drafted(
        {
            "type": "object",
            "properties": {"text": _TEXT, "answer_type": {"type": "string", "enum": ["text"]}},
            # a gap question is always text, so a draft that leaves the type out is not refused
            # for it (#559): it was one of the reasons scoping failed in the live eval
            "required": ["text"],
            "additionalProperties": False,
        },
        ["gap"],
    ),
]

SCOPING_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "review_question": _TEXT,
        "research_questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_RESEARCH_QUESTIONS,
            "items": _TEXT,
        },
        "questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_QUESTIONS,
            "items": {"anyOf": _DRAFTED_SHAPES},
        },
        "inclusion": {"type": "array", "maxItems": MAX_CRITERIA, "items": _TEXT},
        "exclusion": {"type": "array", "maxItems": MAX_CRITERIA, "items": _TEXT},
        "recommendation": {
            "type": "object",
            "properties": {
                "review_type": {"type": "string", "enum": list(REVIEW_TYPES)},
                "reason": _TEXT,
            },
            "required": ["review_type", "reason"],
            "additionalProperties": False,
        },
        "clarifying_questions": {"type": "array", "maxItems": MAX_CLARIFYING, "items": _TEXT},
        "outcomes": {
            "type": "array",
            "maxItems": MAX_QUESTIONS,
            "items": {
                "type": "object",
                "properties": {"name": _TEXT, "description": _TEXT},
                "required": ["name"],
                "additionalProperties": False,
            },
        },
        "suggestions": {
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "maxItems": MAX_SUGGESTIONS,
                    "items": {"anyOf": _QUESTION_SHAPES},
                },
                "inclusion": {"type": "array", "maxItems": MAX_SUGGESTIONS, "items": _TEXT},
                "exclusion": {"type": "array", "maxItems": MAX_SUGGESTIONS, "items": _TEXT},
            },
            "additionalProperties": False,
        },
    },
    "required": [
        "review_question",
        "research_questions",
        "questions",
        "inclusion",
        "exclusion",
        "recommendation",
    ],
    "additionalProperties": False,
}
"""What the scoping agent submits: texts only; :func:`protocol_from_output` assigns the ids. A
drafted question's ``serves`` names research questions by position (``RQ1`` is the first).
``outcomes`` (H8-12) are optional here; :func:`scoping_output_rules` requires them in a review
type with ``quality_scoring``."""


PLACEHOLDER = (
    r"(?i)(to be (defined|determined|decided|confirmed|specified)"
    r"|\bTB[DC]\b"
    r"|(?<![\w-])(a )?specific (year|date|period|time|language|number|country|region)\b"
    r"|\bYYYY\b|\[[A-Za-z _]+\]|<[A-Za-z _]+>)"
)
"""A blank left in a criterion (``after a specific year (to be defined)``, ``TBD``, ``[year]``):
a screener cannot apply it, so the scoping agent asks in ``clarifying_questions`` instead."""


NEGATED = r"(?i)(\b(not|no|without|lack(s|ing)?)\b|n['\u2019]t\b|\bnon-?\w)"
"""A negation in an exclusion criterion (``Studies not addressing LLMs``, ``Non-empirical
studies``): "met" on it reads as a double negative, and the H8 end-to-end run found screeners
judging it the wrong way round, so the scoping agent writes exclusions as positive conditions."""


def scoping_output_rules(quality_scoring: bool = False) -> dict[str, Any]:
    """The scoping stage's ``output_rules``: no criterion text holds a :data:`PLACEHOLDER` (H6-5),
    no exclusion criterion is :data:`NEGATED`, and with ``quality_scoring`` (a systematic review)
    the draft proposes at least one outcome, which certainty is rated for (H8-6, H8-12).

    Checked by the runtime after :data:`SCOPING_OUTPUT_SCHEMA`, so a breach gets a correction
    turn with the reason; a person's own edits are not checked.
    """
    criterion = {"not": {"pattern": PLACEHOLDER}}
    positive = {
        "not": {
            "pattern": NEGATED,
            "$comment": "an exclusion criterion is worded in the negative: write it as the "
            'positive condition that excludes a paper (not "Studies not addressing LLMs" but '
            '"Studies of systems other than large language models"; not "Non-empirical studies" '
            'but "Opinion pieces, editorials and narrative reviews")',
        }
    }
    rules: dict[str, Any] = {
        "type": "object",
        "properties": {
            "inclusion": {"items": criterion},
            "exclusion": {"items": {"allOf": [criterion, positive]}},
            "suggestions": {"properties": {"exclusion": {"items": positive}}},
        },
    }
    if quality_scoring:
        rules["required"] = ["outcomes"]
        rules["properties"]["outcomes"] = {
            "minItems": 1,
            "$comment": "a systematic review rates the certainty of its outcomes: propose them",
        }
    return rules


def protocol_from_output(output: Any) -> Protocol:
    """Turn the scoping agent's output into a :class:`Protocol`, numbering questions and criteria.

    Raises:
        ProtocolError: the output does not satisfy :data:`SCOPING_OUTPUT_SCHEMA` or the model
            (for example a category question with fewer than two categories), or a research
            question that no question serves.
    """
    try:
        jsonschema.validate(output, SCOPING_OUTPUT_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise ProtocolError(f"invalid scoping output: {_short(exc)}") from exc
    questions = [
        {
            "id": f"Q{n}",
            "text": q["text"],
            "answer_type": q.get("answer_type", "text"),  # only a gap question may leave it out
            "categories": q.get("categories", []),
            "kind": q["kind"],
            "serves": q["serves"],
        }
        for n, q in enumerate(output["questions"], start=1)
    ]
    protocol = _validate(
        {
            "review_question": output["review_question"],
            "research_questions": [
                {"id": f"RQ{n}", "text": t}
                for n, t in enumerate(output["research_questions"], start=1)
            ],
            "questions": questions,
            "inclusion": _criteria("I", output["inclusion"]),
            "exclusion": _criteria("E", output["exclusion"]),
            "recommendation": output["recommendation"],
            "clarifying_questions": output.get("clarifying_questions", []),
            "suggestions": _suggestions(output.get("suggestions") or {}, output["questions"]),
            "outcomes": [
                {"id": f"O{n}", **o} for n, o in enumerate(output.get("outcomes", []), start=1)
            ],
        },
        "scoping output",
    )
    served = {r for q in protocol.questions for r in q.serves}
    unserved = [r.id for r in protocol.research_questions if r.id not in served]
    if unserved:  # the agent's draft is strict; the model is not (old protocols, imports)
        raise ProtocolError(f"invalid scoping output: no question serves {unserved[0]}")
    return protocol


def _suggestions(
    offered: dict[str, Any], drafted: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The agent's optional additions as :class:`Suggestion` data, numbered ``S1…``, at most
    :data:`MAX_SUGGESTIONS` (questions first, then inclusion, then exclusion).

    A suggested question that repeats a drafted one (:func:`is_duplicate`) is dropped, so one
    click never adds a near-duplicate.
    """
    items: list[dict[str, Any]] = [
        {
            "kind": "question",
            "text": q["text"],
            "answer_type": q["answer_type"],
            "categories": q.get("categories", []),
        }
        for q in offered.get("questions", [])
        if not any(is_duplicate(q["text"], d["text"]) for d in drafted)
    ]
    items += [{"kind": "inclusion", "text": t} for t in offered.get("inclusion", [])]
    items += [{"kind": "exclusion", "text": t} for t in offered.get("exclusion", [])]
    return [{"id": f"S{n}", **item} for n, item in enumerate(items[:MAX_SUGGESTIONS], start=1)]


def without_repeated_suggestions(protocol: Protocol) -> Protocol:
    """``protocol`` without the suggested questions that repeat one of its questions, renumbered.

    For a draft whose questions were merged after the agent's output (a person's question list):
    the agent was told not to repeat those questions, so its suggestions were not checked
    against them.
    """
    kept = [
        s
        for s in protocol.suggestions
        if s.kind != "question" or not any(is_duplicate(s.text, q.text) for q in protocol.questions)
    ]
    renumbered = [{**s.model_dump(mode="json"), "id": f"S{n}"} for n, s in enumerate(kept, 1)]
    return _validate({**protocol.model_dump(mode="json"), "suggestions": renumbered}, "protocol")


def accept_suggestion(protocol: Protocol, suggestion_id: str) -> Protocol:
    """``protocol`` with suggestion ``suggestion_id`` moved into its questions or criteria.

    The new item gets the next id of its kind (``Q…``, ``I…``, ``E…``); a question keeps its answer
    type and categories and is marked ``source: user`` (the person chose it).

    Raises:
        ProtocolError: no such suggestion, a question it repeats is already in the protocol (the
            person may have added it by hand), or the protocol would break its limits.
    """
    chosen = next((s for s in protocol.suggestions if s.id == suggestion_id), None)
    if chosen is None:
        raise ProtocolError(f"the protocol has no suggestion {suggestion_id!r}")
    data = protocol.model_dump(mode="json")
    data["suggestions"] = [s for s in data["suggestions"] if s["id"] != suggestion_id]
    if chosen.kind == "question":
        repeated = next((q for q in protocol.questions if is_duplicate(chosen.text, q.text)), None)
        if repeated is not None:
            raise ProtocolError(f"{suggestion_id} repeats {repeated.id}, already in the protocol")
        number = 1 + max((int(q.id[1:]) for q in protocol.questions), default=0)
        data["questions"].append(
            {
                "id": f"Q{number}",
                "text": chosen.text,
                "answer_type": chosen.answer_type,
                "categories": list(chosen.categories),
                "source": "user",
            }
        )
    else:
        key, prefix = ("inclusion", "I") if chosen.kind == "inclusion" else ("exclusion", "E")
        items = getattr(protocol, key)
        number = 1 + max((int(c.id[1:]) for c in items), default=0)
        data[key].append({"id": f"{prefix}{number}", "text": chosen.text})
    return _validate(data, "protocol")


def _criteria(prefix: str, texts: Iterable[str]) -> list[dict[str, str]]:
    return [{"id": f"{prefix}{n}", "text": t} for n, t in enumerate(texts, start=1)]


# ---- a user's question list ----------------------------------------------------------------------

_HEADING = re.compile(r"^#+(\s|$)")
"""A Markdown heading (``# Title``); ``#tags used?`` is a question, not a heading."""
_BULLET = re.compile(r"^(?:[-*•+]|\(?\d+[.)]|Q\d+[.:)])\s+", re.IGNORECASE)


def parse_question_list(data: bytes | str, filename: str) -> tuple[Question, ...]:
    """Read a user's question list as ``source: user`` questions numbered ``Q1…``.

    ``.yaml``/``.yml`` files hold a list of strings, a list of ``{text, answer_type, categories,
    kind}`` or a mapping with that list under ``questions``. Anything else is plain text: one
    question per line, with bullets and numbering (``-``, ``1.``, ``Q3:``) stripped and blank lines
    and ``#`` headings skipped.

    Raises:
        ProtocolError: undecodable, malformed, empty, more than :data:`MAX_QUESTIONS`, or an entry
            that breaks the :class:`Question` model.
    """
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ProtocolError(f"{filename}: not UTF-8 text") from exc
    if filename.lower().endswith((".yaml", ".yml")):
        entries = _yaml_entries(data, filename)
    else:
        entries = [{"text": t} for t in _text_lines(data)]
    if not entries:
        raise ProtocolError(f"{filename}: no questions found")
    if len(entries) > MAX_QUESTIONS:
        raise ProtocolError(f"{filename}: {len(entries)} questions; at most {MAX_QUESTIONS}")
    try:
        return tuple(
            Question.model_validate({**entry, "id": f"Q{n}", "source": "user"})
            for n, entry in enumerate(entries, start=1)
        )
    except ValidationError as exc:
        raise ProtocolError(f"{filename}: {_short(exc)}") from exc


def _text_lines(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or _HEADING.match(line):
            continue
        line = _BULLET.sub("", line).strip()
        if line:
            lines.append(line)
    return lines


def _yaml_entries(text: str, filename: str) -> list[dict[str, Any]]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProtocolError(f"{filename}: not valid YAML: {_short(exc)}") from exc
    if isinstance(data, dict) and set(data) == {"questions"}:
        data = data["questions"]
    if data is None:
        return []
    if not isinstance(data, list):
        raise ProtocolError(f"{filename}: expected a list of questions")
    entries: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, str):
            entries.append({"text": item.strip()})
        elif isinstance(item, dict) and set(item) <= {"text", "answer_type", "categories", "kind"}:
            entries.append(dict(item))
        else:
            raise ProtocolError(
                f"{filename}: each question is a string or a mapping with text, answer_type, "
                "categories, kind"
            )
    return entries


def normalise_question(text: str) -> str:
    """Text for duplicate detection: NFKC, case-folded, punctuation dropped, spaces collapsed."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", folded).split())


def is_duplicate(a: str, b: str) -> bool:
    """Whether two question texts say the same thing (see :data:`DUPLICATE_RATIO`)."""
    na, nb = normalise_question(a), normalise_question(b)
    return na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= DUPLICATE_RATIO


def merge_questions(user: Sequence[Question], agent: Sequence[Question]) -> tuple[Question, ...]:
    """The user's questions first (``source: user``), then the agent's, renumbered ``Q1…``.

    Nothing is dropped: an agent question that duplicates a user question is kept with
    ``duplicate_of`` set to that user question's new id, so the person sees both and decides.
    """
    merged = [q.model_copy(update={"source": "user", "duplicate_of": None}) for q in user]
    new_ids = [f"Q{n}" for n in range(1, len(merged) + 1)]
    out = [q.model_copy(update={"id": new_ids[i]}) for i, q in enumerate(merged)]
    for q in agent:
        twin = next((out[i].id for i, u in enumerate(merged) if is_duplicate(q.text, u.text)), None)
        out.append(
            q.model_copy(update={"id": f"Q{len(out) + 1}", "source": "agent", "duplicate_of": twin})
        )
    return tuple(Question.model_validate(q.model_dump()) for q in out)


CHANGES_SHOWN = 3
"""How many added or removed items a line of :func:`protocol_changes` names before "and N more"."""
_QUOTE_CHARS = 60


def protocol_changes(old: Protocol, new: Protocol) -> tuple[str, ...]:
    """What changed from ``old`` to ``new``, one short line per part that changed (#224).

    Items are matched by their text, not their id, because ids are renumbered when one is removed:
    a reworded item reads as one removed and one added. A question whose text is kept but whose
    answer type, categories, kind or research questions served changed reads as changed, and so
    does an outcome whose description changed. Questions with the same text (a duplicate marked
    ``duplicate_of``) count once. Empty when nothing a reader of the draft would see changed."""
    lines: list[str] = []
    if old.review_question != new.review_question:
        lines.append(f"Review question: now {_quoted(new.review_question)}")
    lines += _set_change(
        "Research questions",
        [r.text for r in old.research_questions],
        [r.text for r in new.research_questions],
    )
    old_q = {q.text: q for q in old.questions}
    new_q = {q.text: q for q in new.questions}
    changed = [
        text
        for text, q in new_q.items()
        if text in old_q
        and (q.answer_type, q.categories, q.kind, q.serves)
        != (old_q[text].answer_type, old_q[text].categories, old_q[text].kind, old_q[text].serves)
    ]
    lines += _set_change("Questions", list(old_q), list(new_q), changed)
    lines += _set_change(
        "Inclusion", [c.text for c in old.inclusion], [c.text for c in new.inclusion]
    )
    lines += _set_change(
        "Exclusion", [c.text for c in old.exclusion], [c.text for c in new.exclusion]
    )
    old_o = {o.name: o.description for o in old.outcomes}
    new_o = {o.name: o.description for o in new.outcomes}
    described = [n for n, d in new_o.items() if n in old_o and d != old_o[n]]
    lines += _set_change("Outcomes", list(old_o), list(new_o), described)
    old_type = old.recommendation.review_type if old.recommendation else None
    new_type = new.recommendation.review_type if new.recommendation else None
    if old_type != new_type:
        now = f"now {new_type}" if new_type else "none recommended now"
        lines.append(f"Recommended review type: {now}")
    return tuple(lines)


def _set_change(
    part: str, old: Sequence[str], new: Sequence[str], changed: Sequence[str] = ()
) -> list[str]:
    added = [t for t in new if t not in old]
    removed = [t for t in old if t not in new]
    said = [
        f"{verb} {_some(items)}"
        for verb, items in (("added", added), ("removed", removed), ("changed", changed))
        if items
    ]
    return [f"{part}: " + "; ".join(said)] if said else []


def _some(items: Sequence[str]) -> str:
    shown = ", ".join(_quoted(t) for t in items[:CHANGES_SHOWN])
    more = len(items) - CHANGES_SHOWN
    return f"{shown} and {more} more" if more > 0 else shown


def _quoted(text: str) -> str:
    text = " ".join(text.split())
    if len(text) > _QUOTE_CHARS:
        text = text[: _QUOTE_CHARS - 1].rstrip() + "…"
    return f"“{text}”"
