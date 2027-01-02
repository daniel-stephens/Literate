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


def test_a_skipped_protected_slot_is_not_done() -> None:
    s = InterviewState()
    s.date_range.status = "skipped"
    assert not slot_done(s, "date_range")


def test_contains_normalises_case_quotes_dashes_and_spaces() -> None:
    assert g.contains("Studies from 2000\u20132010,  \u201cplease\u201d", '2000-2010, "please"')
    assert not g.contains("anything", "")
    assert not g.contains("anything", "something else")


def test_delegation_is_found_in_the_quoting_sentence_only() -> None:
    msg = "Years since 2015. For places, you pick."
    assert not g.delegates(msg, "since 2015")
    assert not g.delegates(msg, "Years since 2015.")  # its own full stop ends the sentence
    assert g.delegates(msg, "For places")


@pytest.mark.parametrize(
    ("value", "quote", "ok"),
    [
        ("US", "US studies", True),
        ("United States", "US studies", True),
        ("United States", "studies from the U.S. only", True),
        ("United States", "two of us will screen, in English", False),
        ("United States", "studies from Latin America", False),
        ("United States", "North America only", False),
        ("US", "two of us will screen", False),
        ("the US", "two of us will screen", False),
        ("US only", "two of us will screen", False),
        ("the US", "the US and Canada", True),
        ("US", "let us know", False),
        ("US", "US studies", True),
        ("America", "studies from Latin America", False),
        ("America", "studies from America", True),
        ("UK", "give me a call, uk?", False),
        ("United Kingdom", "the UK and Ireland", True),
        ("United Kingdom", "give me a call, uk?", False),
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
    assert g.last_years("the last twenty-five years") == 25
    assert g.last_years("5 years back") == 5
    assert g.last_years("recent studies") is None


@pytest.mark.parametrize(
    ("quote", "dimension", "ok"),
    [
        ("no limit on dates", "years", True),
        ("any", "years", True),
        ("No limit.", "languages", True),
        ("any year is fine", "years", True),
        ("languages: any", "languages", True),
        ("any country, in English, but not China", "places", False),
        ("any country, any language, except China", "places", False),
        ("any year, in English, since 2015", "years", False),
        ("any language, English only", "languages", False),
        ("any country, all European countries", "places", False),
        ("Should we include all languages?", "languages", False),
        ("We can't, realistically, read all languages", "languages", False),
        ("any country, in English, any year", "places", True),
        ("Any country is fine. We are two.", "places", True),
        ("any country, in English", "places", True),
        ("any country, in English", "languages", False),
        ("any randomised trial", "evidence", False),
        ("all studies since 2015", "years", False),
        ("not all years", "years", False),
        ("any type of evidence", "evidence", True),
        ("dates", "years", False),
        ("any country in Europe", "places", False),
        ("any country, except China", "places", False),
        ("We can't read all languages", "languages", False),
        ("I don't want all years", "years", False),
        ("we cannot cover every country", "places", False),
        ("any country, in Europe", "places", False),
        ("any year, since 2015", "years", False),
        ("any country, just not China", "places", False),
        ("any country, with the exception of China", "places", False),
        ("any country, in English, but not China", "places", False),
        ("any country, any language, except China", "places", False),
        ("any year, in English, since 2015", "years", False),
        ("any language, English only", "languages", False),
        ("any country, all European countries", "places", False),
        ("Should we include all languages?", "languages", False),
        ("We can't, realistically, read all languages", "languages", False),
        ("any country, in English, any year", "places", True),
        ("Any country is fine. We are two.", "places", True),
        ("any country, in English", "places", True),
        ("no limit on dates, in English", "years", True),
        ("no limit on dates, any language", "years", True),
        ("it doesn't matter", "years", True),
        ("any country, but not China", "places", False),
        ("all languages, except German", "languages", False),
        ("any country excluding China", "places", False),
        ("any study involving adults", "evidence", False),
        ("languages: any European language", "languages", False),
        ("any country is fine", "places", True),
        ("any country in the world", "places", True),
        ("any year since 2015", "years", False),
        ("all languages except German", "languages", False),
        ("any study of adults", "evidence", False),
        ("any type of evidence published in journals", "evidence", False),
        ("any country, in English, but not China", "places", False),
        ("any country, any language, except China", "places", False),
        ("any year, in English, since 2015", "years", False),
        ("any language, English only", "languages", False),
        ("any country, all European countries", "places", False),
        ("Should we include all languages?", "languages", False),
        ("We can't, realistically, read all languages", "languages", False),
        ("any country, in English, any year", "places", True),
        ("Any country is fine. We are two.", "places", True),
        ("any country, in English", "places", True),
        ("no limit on dates, in English", "years", True),
        ("any language is fine", "languages", True),
        ("any language is fine in Europe", "languages", False),
    ],
)
def test_says_no_limit(quote: str, dimension: g.Dimension, ok: bool) -> None:
    assert g.says_no_limit(quote, dimension) is ok


@pytest.mark.parametrize(
    ("quote", "n"),
    [
        ("just me", 1),
        ("Only I will be screening", 1),
        ("one person", 1),
        ("three reviewers", 3),
        ("twenty-five reviewers", 25),
        ("2", 2),
        ("myself and two colleagues", None),
        ("just me and Ana", None),
        ("Ana and I will screen", None),
        ("my colleague and I will be screening", None),
        ("Ana and myself", None),
        ("two reviewers and me", None),
        ("not just me", None),
        ("I'm not alone", None),
        ("not by myself", None),
        ("I will be screening alongside Ana", None),
        ("two or three reviewers", None),
        ("just one or two", None),
        ("2 to 3 people", None),
        ("soon", None),
    ],
)
def test_screeners_in(quote: str, n: int | None) -> None:
    assert g.screeners_in(quote) == n


@pytest.mark.parametrize(
    ("text", "weeks"),
    [
        ("2 weeks", 2.0),
        ("a month", 4.33),
        ("10 days", 1.43),
        ("three weeks", 3.0),
        ("twenty-five weeks", 25.0),
        ("half a year", None),
        ("two or three weeks", None),
        ("3 to 4 weeks", None),
        ("3-4 weeks", None),
        ("between 3 and 4 weeks", None),
        ("1 month and 2 weeks", None),
        ("soon", None),
    ],
)
def test_weeks_in(text: str, weeks: float | None) -> None:
    assert g.weeks_in(text) == weeks


@pytest.mark.parametrize(
    ("message", "yes"),
    [
        ("Yes, exactly.", True),
        ("That's right", True),
        ("correct", True),
        ("that's not right", False),
        ("That can't be right", False),
        ("None of that is right", False),
        ("I'm busy right now", False),
        ("Is that correct?", False),
        ("Yes? I'm not sure", False),
        ("Right now I'm busy", False),
        ("Yes, but start from 2010", False),
        ("Sure, except the dates", False),
        ("Right, let me think", False),
        ("Correct the dates please", False),
        ("Correct.", True),
        ("Yes, maybe", False),
    ],
)
def test_affirms(message: str, yes: bool) -> None:
    assert g.affirms(message) is yes


def test_denies() -> None:
    assert g.denies("No, that's wrong.") and g.denies("That can't be right")
    assert not g.denies("yes")
    assert not g.denies("No limit on dates") and not g.denies("None needed.")
    assert g.denies("No, and no limit on dates either")


def test_mask_papers_keeps_case_and_cuts_whole_papers() -> None:
    msg = "I like this. Abstract: 2000-2010 data. End. More text. End. Thanks, Bo."
    masked = g.mask_papers(msg, [("Abstract:", "End.")])
    assert masked.papers == ["Abstract: 2000-2010 data. End. More text. End."]
    assert masked.own == "I like this. Thanks, Bo." and masked.unmatched == []


def test_mask_papers_stops_at_the_next_paper() -> None:
    msg = "P1: alpha. End. P2: beta 2001. End. Mine: since 2015."
    masked = g.mask_papers(msg, [("P1:", "End."), ("P2:", "End.")])
    assert masked.papers == ["P1: alpha. End.", "P2: beta 2001. End."]
    assert masked.own == "Mine: since 2015."


def test_mask_papers_reports_unfound_spans() -> None:
    masked = g.mask_papers("hello there 2000-2010", [("missing", "words")])
    assert masked.own == "hello there 2000-2010" and masked.papers == []
    assert masked.unmatched == [("missing", "words")]
