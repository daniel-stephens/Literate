"""The screening checklist and the rule that turns it into a decision (SPEC §3.8 filter, rule 2).

The filter agent judges every inclusion and exclusion criterion of the adopted protocol for one
paper (:data:`SCREENING_OUTPUT_SCHEMA`). :func:`checklist_from_output` checks that each criterion is
judged exactly once, and :func:`decide` derives include / exclude / unsure from the checklist by a
fixed rule, so a recorded decision always follows from its recorded checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import jsonschema
from pydantic import ValidationError

from literate.core.models import MAX_CHECK_REASON, CriterionCheck, DecisionValue
from literate.core.protocol import MAX_CRITERIA, Protocol

MAX_REASON = MAX_CHECK_REASON
_ERROR_CHARS = 300


class ScreeningError(ValueError):
    """Agent output that is not a complete, valid checklist for the protocol."""


SCREENING_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "checks": {
            "type": "array",
            "minItems": 1,
            "maxItems": 2 * MAX_CRITERIA,  # inclusion and exclusion criteria
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": r"^[IE][1-9]\d*$"},
                    "verdict": {"type": "string", "enum": ["met", "not_met", "unclear"]},
                    "reason": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_REASON,
                        "pattern": r"\S",
                    },
                },
                "required": ["id", "verdict", "reason"],
                "additionalProperties": False,
            },
        },
        "reason": {"type": "string", "minLength": 1, "maxLength": MAX_REASON, "pattern": r"\S"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "excluded_by": {"type": ["string", "null"], "pattern": r"^(E[1-9]\d*|other)$"},
    },
    "required": ["checks", "reason", "confidence"],
    "additionalProperties": False,
}
"""What the filter agent submits for one paper: a verdict per criterion, a reason, a confidence,
and ``excluded_by``: the exclusion criterion that excludes the paper, ``other`` when none does but
an inclusion criterion is not met, or ``null`` when nothing excludes it. An inclusion id is never
an exclusion reason (H8-12). ``excluded_by`` is optional in the schema; when given,
:func:`screening_output_rules` checks it against the verdicts."""


@dataclass(frozen=True)
class Screening:
    """A checked checklist for one paper, with the decision it leads to (:func:`decide`)."""

    checks: tuple[CriterionCheck, ...]
    reason: str
    confidence: float
    decision: DecisionValue
    criterion: str


def criterion_ids(protocol: Protocol) -> list[str]:
    """The ids a checklist must judge: inclusion criteria, then exclusion criteria."""
    return [c.id for c in (*protocol.inclusion, *protocol.exclusion)]


def checklist_from_output(output: Any, protocol: Protocol) -> Screening:
    """The agent's output as a :class:`Screening`, in the protocol's criterion order.

    Raises:
        ScreeningError: the output breaks the schema, or does not judge every criterion of
            ``protocol`` exactly once.
    """
    try:
        jsonschema.validate(output, SCREENING_OUTPUT_SCHEMA)
        checks = [CriterionCheck.model_validate(c) for c in output["checks"]]
    except (jsonschema.ValidationError, ValidationError) as exc:
        raise ScreeningError(f"invalid screening output: {_short(exc)}") from exc
    wanted = criterion_ids(protocol)
    given = [c.id for c in checks]
    repeated = sorted({i for i in given if given.count(i) > 1})
    unknown = [i for i in given if i not in wanted]
    missing = [i for i in wanted if i not in given]
    problems = []
    if repeated:
        problems.append(f"judged more than once: {', '.join(repeated)}")
    if unknown:
        problems.append(f"not in the protocol: {', '.join(unknown)}")
    if missing:
        problems.append(f"not judged: {', '.join(missing)}")
    if problems:
        raise ScreeningError("invalid screening checklist: " + "; ".join(problems))
    order = {i: n for n, i in enumerate(wanted)}
    checks.sort(key=lambda c: order[c.id])
    decision, criterion = decide(protocol, checks)
    return Screening(
        checks=tuple(checks),
        reason=" ".join(output["reason"].split()),
        confidence=float(output["confidence"]),
        decision=decision,
        criterion=criterion,
    )


def decide(protocol: Protocol, checks: list[CriterionCheck]) -> tuple[DecisionValue, str]:
    """The decision a checklist leads to, and the criterion ids that decided it.

    ``exclude`` when an exclusion criterion is ``met`` or an inclusion criterion is ``not_met``;
    ``include`` when every inclusion criterion is ``met`` and every exclusion criterion
    ``not_met``; ``unsure`` otherwise. The criterion is the deciding ids joined by commas (for
    ``include``, every criterion). An exclusion names the exclusion criteria that are ``met``;
    only when none is does it name the inclusion criteria that are ``not_met``, so a reason never
    mixes the two (``I1,E2``, H8-12).

    Raises:
        ValueError: ``checks`` is empty (a protocol with no criteria cannot be screened).
    """
    if not checks:
        raise ValueError("a checklist needs at least one criterion")
    inclusion = {c.id for c in protocol.inclusion}
    excluding = [c.id for c in checks if c.id not in inclusion and c.verdict == "met"] or [
        c.id for c in checks if c.id in inclusion and c.verdict == "not_met"
    ]
    if excluding:
        return "exclude", ",".join(excluding)
    unclear = [c.id for c in checks if c.verdict == "unclear"]
    if unclear:
        return "unsure", ",".join(unclear)
    return "include", ",".join(c.id for c in checks)


def screening_output_rules(protocol: Protocol) -> dict[str, Any]:
    """Output rules the runtime checks after the schema: ``excluded_by`` agrees with the verdicts.

    A breach gets a correction turn (H6-1) whose message says what is wrong. When given,
    ``excluded_by`` is an exclusion criterion of ``protocol`` judged ``met``; ``other`` or ``null``
    only when no exclusion criterion is ``met``; and ``null`` only when no inclusion criterion is
    ``not_met``. An exclusion criterion marked ``met`` while the agent names no exclusion for it is
    the inverted verdict the H8 end-to-end run found ("E3 met: the study addresses LLMs", against
    "Studies not addressing LLMs"); the correction turn makes the agent face it (H8-12).
    """
    exclusion = [c.id for c in protocol.exclusion]
    inclusion = [c.id for c in protocol.inclusion]

    def named(value: Any) -> dict[str, Any]:
        key = "const" if not isinstance(value, list) else "enum"
        return {"properties": {"excluded_by": {key: value}}, "required": ["excluded_by"]}

    def judged(ids: list[str], verdict: str) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"id": {"enum": ids}, "verdict": {"const": verdict}},
            "required": ["id", "verdict"],
        }

    rules: list[dict[str, Any]] = [
        {
            "if": named(e),
            "then": {
                "properties": {
                    "checks": {
                        "contains": {
                            **judged([e], "met"),
                            "$comment": f'excluded_by names {e}, but {e} is not judged "met": '
                            "name the exclusion criterion that applies, or fix its verdict",
                        }
                    }
                }
            },
        }
        for e in exclusion
    ]
    if exclusion:
        rules.append(
            {
                "if": named(["other", None]),
                "then": {
                    "properties": {
                        "checks": {
                            "not": {
                                "contains": judged(exclusion, "met"),
                                "$comment": 'an exclusion criterion is judged "met", which '
                                "means the paper is excluded for that reason, but excluded_by "
                                "does not name it: name it, or, if the exclusion does not apply "
                                'to this paper, its verdict is "not_met"',
                            }
                        }
                    }
                },
            }
        )
    if inclusion:
        rules.append(
            {
                "if": named(None),
                "then": {
                    "properties": {
                        "checks": {
                            "not": {
                                "contains": judged(inclusion, "not_met"),
                                "$comment": 'an inclusion criterion is judged "not_met", which '
                                'excludes the paper, but excluded_by is null: set it to "other" '
                                "(or to the exclusion criterion that applies)",
                            }
                        }
                    }
                },
            }
        )
    return {
        "type": "object",
        "properties": {"excluded_by": {"enum": [*exclusion, "other", None]}},
        "allOf": rules,
    }


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"
