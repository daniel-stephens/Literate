"""The directions document (H1-6): agent output, file form and the request a choice drafts with."""

from __future__ import annotations

import pytest

from literate.core.directions import (
    DirectionsError,
    directions_from_output,
    directions_from_yaml,
    directions_to_yaml,
    draft_request,
)

ONE = {
    "title": "Benchmarks",
    "review_question": "Which benchmarks test long-document reasoning?",
    "finds": "The benchmarks and what they measure.",
    "helps": "People choosing an evaluation.",
    "scope": "narrow",
    "query": "long-context benchmark",
}


def test_numbered_and_round_trips() -> None:
    parsed = directions_from_output({"directions": [ONE, {**ONE, "title": "Methods"}]}, "help me")
    assert [d.id for d in parsed.directions] == ["D1", "D2"] and parsed.request == "help me"
    assert directions_from_yaml(directions_to_yaml(parsed)) == parsed


@pytest.mark.parametrize(
    "output",
    [
        {"directions": [ONE]},
        {"directions": [ONE] * 5},
        {"directions": [ONE, {**ONE, "query": " "}]},
        {"directions": [ONE, ONE], "extra": 1},
    ],
)
def test_bad_output(output: dict[str, object]) -> None:
    with pytest.raises(DirectionsError):
        directions_from_output(output, "")


def test_bad_file() -> None:
    with pytest.raises(DirectionsError, match="not valid YAML"):
        directions_from_yaml("directions: [")
    with pytest.raises(DirectionsError):
        directions_from_yaml("directions: []\n")


def test_draft_request_carries_the_direction() -> None:
    direction = directions_from_output({"directions": [ONE, ONE]}, "").directions[0]
    text = draft_request(direction)
    assert "Which benchmarks test long-document reasoning?" in text and "Scope: narrow" in text
    assert "Pilot query the person saw counts for: long-context benchmark" in text
