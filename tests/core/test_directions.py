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
    assert "Suggested search query: long-context benchmark" in text


STORED_WITH_PILOTS = """\
request: something on LLMs
directions:
- id: D1
  title: Angle 1
  review_question: How is angle 1 studied?
  finds: What angle 1 finds.
  helps: Researchers choosing a benchmark.
  scope: medium
  query: long context angle1
  pilot:
    database: semantic_scholar
    total: 2000
    examples:
    - id: semantic_scholar-1-0
      title: Paper 0
      year: 2024
      venue: null
      doi: null
      url: null
      abstract: xxxx…
    reason: null
- id: D2
  title: Angle 2
  review_question: How is angle 2 studied?
  finds: What angle 2 finds.
  helps: Researchers choosing a benchmark.
  scope: broad
  query: long context angle2
  pilot:
    database: null
    total: null
    examples: []
    reason: 'searching is switched off: papers are added by upload'
notes: null
"""
"""A directions version as the code before #974 wrote it: one pilot that ran, one that did not."""


def test_a_direction_stored_with_a_pilot_still_loads() -> None:
    # #974 took the pilot searches out with no migration: old pilots read as they were written
    loaded = directions_from_yaml(STORED_WITH_PILOTS)
    first, second = loaded.directions
    assert first.query == "long context angle1"
    assert first.pilot is not None and first.pilot.database == "semantic_scholar"
    assert first.pilot.total == 2000 and first.pilot.examples[0].title == "Paper 0"
    assert second.pilot is not None and second.pilot.total is None
    assert "switched off" in (second.pilot.reason or "")
    assert directions_from_yaml(directions_to_yaml(loaded)) == loaded
    assert "Suggested search query: long context angle2" in draft_request(second)
