"""Appraisal tool files: the shipped ones validate, malformed ones are refused (issue #385)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from literate.core.appraisal_tools import AppraisalToolError, load_tool, parse_tool
from literate.core.review_types import SYSTEMATIC_APPRAISAL_TOOL


def test_both_shipped_tools_validate() -> None:
    se = load_tool(SYSTEMATIC_APPRAISAL_TOOL)
    assert se.id == "se-quality-2008" and not se.categories and not se.overall_score
    assert [c.id for c in se.all_items()] == [str(n) for n in range(1, 12)]  # Table 3's 11
    assert se.screening is not None and se.screening.stop_groups == (("1",), ("2", "3"))
    assert [a.id for a in se.answers if a.needs_quote] == ["yes"]
    mmat = load_tool("mmat-2018")
    assert [c.id for c in mmat.categories] == [
        "qualitative",
        "rct",
        "nonrandomized",
        "descriptive",
        "mixed",
    ]
    assert len(mmat.all_items()) == 2 + 5 * 5
    assert not mmat.answer("cant_tell").needs_quote and mmat.answer("no").needs_quote


def test_categories_and_screening_rules() -> None:
    mmat = load_tool("mmat-2018")
    assert mmat.category_problem(["qualitative"]) is None
    assert mmat.category_problem(["mixed", "qualitative", "rct"]) is None
    assert mmat.category_problem(["mixed", "qualitative"]) is not None  # a quantitative one too
    assert mmat.category_problem(["qualitative", "rct"]) == "choose one category"
    assert mmat.category_problem([]) is not None
    assert [i for _, i in [(c, x.id) for c, x in mmat.criteria_for(["rct"])]] == [
        "2.1",
        "2.2",
        "2.3",
        "2.4",
        "2.5",
    ]
    assert mmat.stops({"S1": "yes", "S2": "cant_tell"}) and not mmat.stops(
        {"S1": "yes", "S2": "yes"}
    )
    se = load_tool("se-quality-2008")
    assert se.category_problem(["x"]) is not None
    assert se.stops({"1": "no", "2": "yes", "3": "yes"})
    assert se.stops({"1": "yes", "2": "no", "3": "no"})
    assert not se.stops({"1": "yes", "2": "no", "3": "yes"})  # both 2 and 3 must fail


def _tool(**changes: Any) -> str:
    data: dict[str, Any] = {
        "id": "t",
        "version": "1",
        "name": "T",
        "source": "A source",
        "overall_score": False,
        "answers": [
            {"id": "yes", "label": "Yes", "needs_quote": True},
            {"id": "no", "label": "No", "needs_quote": False},
        ],
        "pass_answer": "yes",
        "criteria": [{"id": "c1", "text": "Is it so?"}],
    }
    data.update(changes)
    return yaml.safe_dump({k: v for k, v in data.items() if v is not None})


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"answers": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}, "needs_quote"),
        (
            {
                "answers": [
                    {"id": "yes", "label": "Yes", "needs_quote": "sometimes"},
                    {"id": "no", "label": "No", "needs_quote": False},
                ]
            },
            "needs_quote",
        ),
        ({"pass_answer": "maybe"}, "pass_answer"),
        ({"overall_score": True}, "overall_score must be false"),
        ({"criteria": None}, "either criteria or categories"),
        ({"criteria": [{"id": "c1", "text": "a"}, {"id": "c1", "text": "b"}]}, "unique"),
        (
            {"screening": {"items": [{"id": "s1", "text": "?"}], "stop_groups": [["s9"]]}},
            "stop group",
        ),
        (
            {
                "criteria": None,
                "categories": [
                    {
                        "id": "a",
                        "name": "A",
                        "criteria": [{"id": "c1", "text": "?"}],
                        "requires": ["z"],
                    }
                ],
            },
            "requires unknown",
        ),
        ({"id": "other"}, "has id 'other'"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_a_malformed_tool_is_refused_with_the_reason(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(AppraisalToolError, match=reason):
        parse_tool(_tool(**changes), "t")


def test_unknown_or_unsafe_names_are_refused() -> None:
    assert parse_tool(_tool(), "t").id == "t"
    for name in ("nope", "../x", "a/b"):
        with pytest.raises(AppraisalToolError, match="no appraisal tool"):
            load_tool(name)
    with pytest.raises(AppraisalToolError, match="invalid"):
        parse_tool(": not yaml : [", "t")
