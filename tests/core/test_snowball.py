"""The snowball draft document and the agent's selection (issue H2-6b)."""

from __future__ import annotations

import pytest

from literate.core.snowball import (
    Candidate,
    FoundBy,
    LookupCounts,
    SnowballDraft,
    SnowballError,
    draft_from_yaml,
    draft_to_yaml,
    selection_from_output,
)

FOUND = (FoundBy(seed="p-1", direction="citations", database="openalex", run_id="citations-1"),)


def _draft() -> SnowballDraft:
    return SnowballDraft(
        protocol_version=2,
        lookups=("citations-1",),
        lookup_counts=LookupCounts(ok=1),
        candidates=(
            Candidate(id="openalex-W1", title="One", year=2024, found_by=FOUND),
            Candidate(id="openalex-W2", title="Two", found_by=FOUND, shown=False),
        ),
    )


def test_selection_and_yaml_round_trip() -> None:
    draft = selection_from_output(
        {"selected": [{"id": "openalex-W1", "reason": "Meets I1."}], "notes": "Few candidates."},
        _draft(),
    )
    assert [s.id for s in draft.selected] == ["openalex-W1"] and draft.notes == "Few candidates."
    assert draft_from_yaml(draft_to_yaml(draft)) == draft


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ({"selected": [{"id": "openalex-W2", "reason": "r"}]}, "not shown candidates"),
        ({"selected": [{"id": "openalex-W9", "reason": "r"}]}, "not shown candidates"),
        ({"selected": [{"id": "openalex-W1", "reason": "r"}] * 2}, "selected once"),
        ({"selected": [{"id": "openalex-W1", "reason": " "}]}, "invalid snowball output"),
        ({"selected": [], "extra": 1}, "invalid snowball output"),
        ({}, "invalid snowball output"),
    ],
)
def test_bad_selections_are_refused(output: dict[str, object], message: str) -> None:
    with pytest.raises(SnowballError, match=message):
        selection_from_output(output, _draft())


def test_candidates_need_a_finder_and_unique_ids() -> None:
    with pytest.raises(ValueError):
        Candidate(id="x", title="t", found_by=())
    with pytest.raises(ValueError, match="unique"):
        SnowballDraft(protocol_version=1, candidates=(_draft().candidates[0],) * 2)


@pytest.mark.parametrize("text", ["lookups: [", "protocol_version: 0\n", "- a list"])
def test_unreadable_drafts(text: str) -> None:
    with pytest.raises(SnowballError):
        draft_from_yaml(text)


def test_lookup_counts_add_up_to_the_lookups() -> None:
    with pytest.raises(ValueError, match="add up"):
        SnowballDraft(protocol_version=1, lookups=("a", "b"), lookup_counts=LookupCounts(ok=1))
    draft = SnowballDraft(
        protocol_version=1,
        lookups=("a", "b"),
        lookup_counts=LookupCounts(ok=1, failed=1),
        lookup_problems=("openalex: HTTP 503",),
    )
    assert draft.lookup_counts.total == 2
    assert draft_from_yaml(draft_to_yaml(draft)) == draft
