"""The screening checklist and the decision rule (issue H3-1a)."""

from __future__ import annotations

from typing import Any

import pytest

from literate.core.models import CriterionCheck
from literate.core.protocol import Criterion, Protocol, Question
from literate.core.screening import ScreeningError, checklist_from_output, criterion_ids, decide

PROTOCOL = Protocol(
    review_question="How are LLMs evaluated on long documents?",
    questions=(Question(id="Q1", text="Which benchmark?"),),
    inclusion=(Criterion(id="I1", text="Evaluates an LLM"), Criterion(id="I2", text="Long input")),
    exclusion=(Criterion(id="E1", text="Not in English"),),
)


def _checks(**verdicts: str) -> list[CriterionCheck]:
    return [CriterionCheck(id=i, verdict=v, reason=f"{i} reason") for i, v in verdicts.items()]  # type: ignore[arg-type]


def _output(**verdicts: str) -> dict[str, Any]:
    return {
        "checks": [{"id": i, "verdict": v, "reason": f"{i}: why"} for i, v in verdicts.items()],
        "reason": "  An LLM benchmark\n on long inputs. ",
        "confidence": 0.8,
    }


@pytest.mark.parametrize(
    ("verdicts", "decision", "criterion"),
    [
        ({"I1": "met", "I2": "met", "E1": "not_met"}, "include", "I1,I2,E1"),
        ({"I1": "met", "I2": "met", "E1": "met"}, "exclude", "E1"),
        ({"I1": "not_met", "I2": "unclear", "E1": "not_met"}, "exclude", "I1"),
        ({"I1": "not_met", "I2": "met", "E1": "met"}, "exclude", "E1"),  # never I1,E1 (H8-12)
        ({"I1": "met", "I2": "unclear", "E1": "not_met"}, "unsure", "I2"),
        ({"I1": "unclear", "I2": "met", "E1": "unclear"}, "unsure", "I1,E1"),
    ],
)
def test_decide(verdicts: dict[str, str], decision: str, criterion: str) -> None:
    assert decide(PROTOCOL, _checks(**verdicts)) == (decision, criterion)


def test_decide_needs_a_criterion() -> None:
    with pytest.raises(ValueError, match="at least one"):
        decide(PROTOCOL, [])


def test_checklist_in_protocol_order() -> None:
    screening = checklist_from_output(_output(E1="not_met", I2="met", I1="met"), PROTOCOL)
    assert [c.id for c in screening.checks] == criterion_ids(PROTOCOL) == ["I1", "I2", "E1"]
    assert screening.decision == "include" and screening.criterion == "I1,I2,E1"
    assert screening.reason == "An LLM benchmark on long inputs." and screening.confidence == 0.8


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (_output(I1="met", I2="met"), "not judged: E1"),
        (_output(I1="met", I2="met", E1="met", E2="met"), "not in the protocol: E2"),
        (
            {**_output(), "checks": [{"id": "I1", "verdict": "met", "reason": "r"}] * 2},
            "judged more than once: I1",
        ),
        (_output(I1="maybe", I2="met", E1="met"), "invalid screening output"),
        ({**_output(I1="met", I2="met", E1="met"), "confidence": 1.5}, "invalid screening output"),
        ({**_output(I1="met", I2="met", E1="met"), "reason": " "}, "invalid screening output"),
        ({"checks": []}, "invalid screening output"),
        ("include", "invalid screening output"),
    ],
)
def test_bad_checklists_are_refused(output: Any, message: str) -> None:
    with pytest.raises(ScreeningError, match=message):
        checklist_from_output(output, PROTOCOL)


def test_schema_limits_follow_the_models() -> None:
    from literate.core.models import MAX_CHECK_REASON
    from literate.core.protocol import MAX_CRITERIA
    from literate.core.screening import SCREENING_OUTPUT_SCHEMA

    checks = SCREENING_OUTPUT_SCHEMA["properties"]["checks"]
    assert checks["maxItems"] == 2 * MAX_CRITERIA
    assert checks["items"]["properties"]["reason"]["maxLength"] == MAX_CHECK_REASON
    assert SCREENING_OUTPUT_SCHEMA["properties"]["reason"]["maxLength"] == MAX_CHECK_REASON


# ---- excluded_by agrees with the verdicts (H8-12) ----------------------------------------------


def _problem(output: dict[str, Any]) -> str | None:
    from literate.core.screening import SCREENING_OUTPUT_SCHEMA, screening_output_rules
    from literate.runtime.base import check_submission

    return check_submission(output, SCREENING_OUTPUT_SCHEMA, screening_output_rules(PROTOCOL))


@pytest.mark.parametrize(
    ("verdicts", "named", "problem"),
    [
        ({"I1": "not_met", "I2": "met", "E1": "not_met"}, "I1", "does not match"),
        ({"I1": "met", "I2": "met", "E1": "met"}, "E9", "is not one of"),
        ({"I1": "met", "I2": "met", "E1": "not_met"}, "E1", "E1 is not judged"),
        ({"I1": "met", "I2": "met", "E1": "met"}, None, "excluded_by does not name it"),
        ({"I1": "met", "I2": "met", "E1": "met"}, "other", "excluded_by does not name it"),
        ({"I1": "not_met", "I2": "met", "E1": "not_met"}, None, 'set it to "other"'),
    ],
)
def test_excluded_by_that_contradicts_the_verdicts_is_refused(
    verdicts: dict[str, str], named: str | None, problem: str
) -> None:
    found = _problem({**_output(**verdicts), "excluded_by": named})
    assert found is not None and problem in found


@pytest.mark.parametrize(
    ("verdicts", "named"),
    [
        ({"I1": "met", "I2": "met", "E1": "met"}, "E1"),
        ({"I1": "not_met", "I2": "met", "E1": "not_met"}, "other"),
        ({"I1": "met", "I2": "met", "E1": "not_met"}, None),
        ({"I1": "unclear", "I2": "met", "E1": "unclear"}, None),
    ],
)
def test_excluded_by_that_agrees_with_the_verdicts_passes(
    verdicts: dict[str, str], named: str | None
) -> None:
    assert _problem({**_output(**verdicts), "excluded_by": named}) is None


def test_excluded_by_is_optional() -> None:
    assert _problem(_output(I1="met", I2="met", E1="met")) is None
