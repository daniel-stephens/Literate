"""The grounded interview's state and quote checks (#1070)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.store import ProjectStore
from literate.stages.grounded import grounding as g
from literate.stages.grounded.state import (
    SLOTS,
    InterviewState,
    load_state,
    missing_parts,
    render_slot,
    save_state,
    slot_done,
)


def test_a_fresh_state_has_ten_empty_slots() -> None:
    s = InterviewState()
    assert len(SLOTS) == 10
    assert all(s.slot(n).status == "empty" and not slot_done(s, n) for n in SLOTS)
    with pytest.raises(KeyError):
        s.slot("nope")


def test_protected_slots_need_every_part() -> None:
    s = InterviewState()
    s.geography_language.regions, s.geography_language.status = ["US"], "confirmed"
    assert missing_parts(s, "geography_language") == ["languages"]
    s.geography_language.any_language = True
    assert slot_done(s, "geography_language")
    s.resources.screeners, s.resources.status = 1, "confirmed"
    assert missing_parts(s, "resources") == ["deadline"]
    s.evidence_types.status = "confirmed"
    assert missing_parts(s, "evidence_types") == ["included types"]
    s.evidence_types.unrestricted = True
    assert slot_done(s, "evidence_types")
    s.date_range.status = "inferred_unconfirmed"
    s.date_range.start_year = 2015
    assert missing_parts(s, "date_range") == [] and not slot_done(s, "date_range")


def test_skipped_is_done_and_not_discussed() -> None:
    s = InterviewState()
    s.comparison_baseline.status = "skipped"
    assert slot_done(s, "comparison_baseline")
    assert render_slot(s, "comparison_baseline") == "Not discussed"


def test_render_slot_in_plain_words() -> None:
    s = InterviewState()
    s.date_range.start_year, s.date_range.end_year = 2015, 2024
    s.evidence_types.include, s.evidence_types.exclude = ["surveys"], ["opinion pieces"]
    s.geography_language.any_region, s.geography_language.languages = True, ["English"]
    s.resources.screeners, s.resources.deadline_weeks = 2, 6.0
    s.purpose.value = "landscape_mapping"
    assert render_slot(s, "date_range") == "2015 to 2024"
    assert render_slot(s, "evidence_types") == "Include surveys; leave out opinion pieces"
    assert render_slot(s, "geography_language") == "any country; languages: English"
    assert render_slot(s, "resources") == "Screeners: 2; time: 6 weeks"
    assert render_slot(s, "purpose") == "landscape mapping"


def test_state_saves_and_reloads(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "p", "P", "scoping")
    assert load_state(store) == InterviewState()
    s = InterviewState(turn=3)
    s.date_range.start_year, s.date_range.evidence = 2015, ["since 2015"]
    assert save_state(store, s) == 1
    assert load_state(store) == s
    assert (store.path / "protocol" / "interview-state.v001.json").exists()


def test_contains_normalises_case_quotes_dashes_and_spaces() -> None:
    assert g.contains("Studies from 2000\u20132010,  “please”", '2000-2010, "please"')
    assert not g.contains("anything", "")
    assert not g.contains("anything", "something else")


def test_delegation_is_found_in_the_quoting_sentence_only() -> None:
    msg = "Years since 2015. For places, you pick."
    assert not g.delegates(msg, "since 2015")
    assert g.delegates(msg, "For places")


@pytest.mark.parametrize(
    ("value", "quote", "ok"),
    [
        ("US", "US studies", True),
        ("United States", "US studies", True),
        ("English", "US studies", False),
        ("randomized controlled trial", "only RCTs", True),
        ("grey literature", "gray literature too", True),
        ("government reports", "reports from government", True),
        ("surveys", "interviews", False),
    ],
)
def test_words_in_quote(value: str, quote: str, ok: bool) -> None:
    assert g.words_in_quote(value, quote) is ok


def test_years_and_last_years() -> None:
    assert g.years_in("from 1998 to the 2020s") == {1998, 2020}
    assert g.years_in("3000 patients") == set()
    assert g.last_years("the last ten years") == 10
    assert g.last_years("5 years back") == 5
    assert g.last_years("recent studies") is None


def test_no_limit_and_screeners() -> None:
    assert g.says_no_limit("no limit on dates") and g.says_no_limit("any language")
    assert not g.says_no_limit("dates")
    assert g.screeners_in("just me") == 1
    assert g.screeners_in("three reviewers") == 3
    assert g.screeners_in("2") == 2
    assert g.screeners_in("soon") is None


@pytest.mark.parametrize(
    ("text", "weeks"),
    [("2 weeks", 2.0), ("a month", 4.33), ("10 days", 1.43), ("three weeks", 3.0), ("soon", None)],
)
def test_weeks_in(text: str, weeks: float | None) -> None:
    assert g.weeks_in(text) == weeks


def test_affirms_and_denies() -> None:
    assert g.affirms("Yes, exactly.")
    assert not g.affirms("that's not right")
    assert g.denies("No, that's wrong.") and not g.denies("yes")


def test_mask_papers() -> None:
    own, papers = g.mask_papers(
        "I like this. Abstract: 2000-2010 data. End.", [("Abstract:", "End.")]
    )
    assert "2000" not in own and papers == ["abstract: 2000-2010 data. end."]
    own, papers = g.mask_papers("hello there", [("missing", "words")])
    assert own == "hello there" and papers == []
