"""The grounded interview's updater (#1078): the offline table and rules."""

from __future__ import annotations

from datetime import date

from literate.stages.grounded.state import (
    InterviewState,
    missing_parts,
    render_slot,
    slot_done,
)
from literate.stages.grounded.updater import (
    DatesProposal,
    Delegation,
    EvidenceProposal,
    ListChange,
    OptionChoice,
    PastedPaper,
    PlacesProposal,
    Proposal,
    Quoted,
    Reply,
    ResourcesProposal,
    apply,
)

TODAY = date(2027, 1, 1)


def q(value: object, quote: str, source: str = "user") -> Quoted:
    return Quoted(value=value, quote=quote, source=source)  # type: ignore[arg-type]


def later() -> InterviewState:
    """A state past its first turn, so unprotected values confirm on a valid quote."""
    return InterviewState(turn=1)


def run(message: str, proposal: Proposal, state: InterviewState | None = None) -> InterviewState:
    return apply(state or later(), proposal, message, today=TODAY).state


# -- the offline table (issue #1078) ------------------------------------------------------------


def test_since_2015_is_confirmed() -> None:
    s = run(
        "Studies since 2015 please.",
        Proposal(date_range=DatesProposal(start_year=q(2015, "since 2015"))),
    )
    assert s.date_range.start_year == 2015 and s.date_range.status == "confirmed"
    assert s.date_range.evidence == ["since 2015"] and slot_done(s, "date_range")


def test_last_ten_years_is_computed_by_code() -> None:
    p = Proposal(date_range=DatesProposal(start_year=q(2000, "the last 10 years")))
    s = run("Only the last 10 years.", p)
    assert s.date_range.start_year == 2017 and s.date_range.status == "confirmed"


def test_recent_studies_is_not_a_year() -> None:
    update = apply(
        later(),
        Proposal(date_range=DatesProposal(start_year=q(2020, "recent studies"))),
        "I want recent studies.",
        today=TODAY,
    )
    assert update.state.date_range.start_year is None
    assert update.state.date_range.status == "empty"
    assert update.dropped and "not in the quote" in update.dropped[0]


def test_you_pick_is_rejected_and_delegated() -> None:
    msg = "For years, you pick whatever makes sense."
    p = Proposal(
        date_range=DatesProposal(start_year=q(2015, "you pick whatever makes sense")),
        delegated=[Delegation(slot="date_range", quote="you pick whatever makes sense")],
    )
    s = run(msg, p)
    assert s.date_range.start_year is None and s.date_range.status == "empty"
    assert s.delegated == ["date_range"]


def test_us_studies_keeps_us_and_drops_english() -> None:
    p = Proposal(
        geography_language=PlacesProposal(
            regions=ListChange(items=[q("US", "US studies")]),
            languages=ListChange(items=[q("English", "US studies")]),
        )
    )
    s = run("Mostly US studies.", p)
    assert s.geography_language.regions == ["US"] and s.geography_language.languages == []
    assert s.geography_language.status == "confirmed"
    assert missing_parts(s, "geography_language") == ["languages"]
    assert not slot_done(s, "geography_language")


def test_just_me_two_weeks() -> None:
    p = Proposal(
        resources=ResourcesProposal(screeners=q(1, "just me"), deadline_weeks=q(2, "2 weeks"))
    )
    s = run("It's just me, 2 weeks.", p)
    assert (s.resources.screeners, s.resources.deadline_weeks) == (1, 2.0)
    assert slot_done(s, "resources")


def shown_subject() -> InterviewState:
    s = InterviewState(turn=1)
    s.subject_context.value, s.subject_context.status = "adult nurses", "inferred_unconfirmed"
    s.shown_for_confirmation = {"subject_context": s.subject_context.value_fields()}
    return s


def test_thats_not_right_confirms_nothing() -> None:
    p = Proposal(readback_response=Reply(answer="yes", quote="that's not right"))
    s = run("Hmm, that's not right.", p, shown_subject())
    assert s.subject_context.status == "inferred_unconfirmed"


def test_yes_with_nothing_shown_confirms_nothing() -> None:
    state = shown_subject()
    state.shown_for_confirmation = {}
    s = run("yes", Proposal(readback_response=Reply(answer="yes", quote="yes")), state)
    assert s.subject_context.status == "inferred_unconfirmed"


def test_yes_confirms_what_was_shown() -> None:
    s = run(
        "Yes, exactly.",
        Proposal(readback_response=Reply(answer="yes", quote="Yes")),
        shown_subject(),
    )
    assert s.subject_context.status == "confirmed" and s.shown_for_confirmation == {}


def test_yes_does_not_confirm_a_value_changed_since_it_was_shown() -> None:
    state = shown_subject()
    state.subject_context.value = "all nurses"
    s = run("Yes.", Proposal(readback_response=Reply(answer="yes", quote="Yes")), state)
    assert s.subject_context.status == "inferred_unconfirmed"


def test_no_clears_what_was_shown_unless_corrected() -> None:
    s = run(
        "No, that's wrong.",
        Proposal(readback_response=Reply(answer="no", quote="No")),
        shown_subject(),
    )
    assert s.subject_context.status == "empty" and s.subject_context.value is None
    corrected = run(
        "No, it should be student nurses.",
        Proposal(
            readback_response=Reply(answer="no", quote="No"),
            subject_context=q("student nurses", "student nurses"),
        ),
        shown_subject(),
    )
    assert corrected.subject_context.value == "student nurses"
    assert corrected.subject_context.status == "confirmed"


def test_abstract_years_never_become_the_date_range() -> None:
    paper = "Abstract: we reviewed studies published 2000-2010 on staffing. Conclusion: more staff."
    msg = f"Here is a paper I like. {paper}"
    p = Proposal(
        seed_papers=[
            PastedPaper(opening="Abstract: we reviewed", closing="more staff.", year=2011)
        ],
        date_range=DatesProposal(
            start_year=q(2000, "published 2000-2010"), end_year=q(2010, "published 2000-2010")
        ),
        focus_intervention=q("staffing", "on staffing", source="seed_paper"),
    )
    s = run(msg, p)
    assert s.date_range.status == "empty" and s.date_range.start_year is None
    assert s.seed_papers[0].year == 2011
    assert s.focus_intervention.status == "inferred_unconfirmed"
    assert s.focus_intervention.source == "seed_paper"


def test_seed_paper_source_never_fills_a_protected_slot() -> None:
    p = Proposal(date_range=DatesProposal(start_year=q(2009, "2009", source="seed_paper")))
    assert run("My papers are from 2009.", p).date_range.status == "empty"


def test_no_limit_on_dates_is_confirmed() -> None:
    s = run(
        "No limit on dates.",
        Proposal(date_range=DatesProposal(unrestricted=q(True, "No limit on dates"))),
    )
    assert s.date_range.unrestricted and s.date_range.status == "confirmed"
    assert render_slot(s, "date_range") == "Any year"


def test_unrestricted_needs_no_limit_words() -> None:
    p = Proposal(date_range=DatesProposal(unrestricted=q(True, "dates")))
    assert run("Dates are fine.", p).date_range.status == "empty"


def test_a_quote_not_in_the_message_is_rejected() -> None:
    p = Proposal(
        evidence_types=EvidenceProposal(include=ListChange(items=[q("RCTs", "only RCTs")]))
    )
    s = run("Anything about nurse staffing.", p)
    assert s.evidence_types.include == [] and s.evidence_types.status == "empty"


# -- further rules --------------------------------------------------------------------------------


def test_first_turn_values_wait_for_a_read_back() -> None:
    p = Proposal(entry_mode="clear_question", subject_context=q("adult nurses", "adult nurses"))
    s = run("I study adult nurses in hospitals.", p, InterviewState())
    assert s.entry_mode == "clear_question" and s.turn == 1
    assert s.subject_context.status == "inferred_unconfirmed" and s.subject_context.source == "user"


def test_an_inferred_value_never_overwrites_a_confirmed_one() -> None:
    state = later()
    state.focus_intervention.value, state.focus_intervention.status = "tele-health", "confirmed"
    p = Proposal(focus_intervention=q("staffing", "staffing levels", source="seed_paper"))
    s = run("Paper text: staffing levels matter.", p, state)
    assert (
        s.focus_intervention.value == "tele-health" and s.focus_intervention.status == "confirmed"
    )


def test_editing_a_confirmed_value_makes_the_gates_due() -> None:
    state = run("Since 2015.", Proposal(date_range=DatesProposal(start_year=q(2015, "Since 2015"))))
    assert not state.gates_due
    s = run(
        "Actually since 2018.",
        Proposal(date_range=DatesProposal(start_year=q(2018, "since 2018"))),
        state,
    )
    assert s.date_range.start_year == 2018 and s.gates_due


def test_a_lettered_choice_counts_only_when_offered() -> None:
    choice = Proposal(option_choice=OptionChoice(slot="date_range", letter="b", quote="b"))
    assert run("b please", choice).date_range.status == "empty"
    state = later()
    state.options_offered = ["date_range"]
    state.delegated = ["date_range"]
    s = run("b please", choice, state)
    assert s.date_range.start_year == 2017 and s.date_range.status == "confirmed"
    assert s.delegated == []


def test_places_any_country_and_languages() -> None:
    p = Proposal(
        geography_language=PlacesProposal(
            any_region=q(True, "any country"),
            languages=ListChange(items=[q("English", "in English")]),
        )
    )
    s = run("Any country, in English.", p)
    assert s.geography_language.any_region and slot_done(s, "geography_language")


def test_evidence_synonyms_and_purpose_values() -> None:
    p = Proposal(
        evidence_types=EvidenceProposal(
            include=ListChange(items=[q("randomized controlled trial", "RCTs")])
        ),
        purpose=q("effectiveness", "whether it works"),
    )
    s = run("I want to know whether it works, RCTs only.", p)
    assert (
        s.evidence_types.include == ["randomized controlled trial"]
        and s.purpose.status == "confirmed"
    )
    bad = run("whether it works", Proposal(purpose=q("does it work", "whether it works")))
    assert bad.purpose.status == "empty"


def test_screeners_must_match_the_quote() -> None:
    p = Proposal(resources=ResourcesProposal(screeners=q(2, "just me")))
    assert run("just me", p).resources.screeners is None


def test_an_end_year_must_be_in_its_quote() -> None:
    p = Proposal(date_range=DatesProposal(end_year=q(2030, "the last 10 years")))
    assert run("The last 10 years.", p).date_range.end_year is None


def test_an_option_replaces_the_whole_slot() -> None:
    state = later()
    state.geography_language.any_region, state.geography_language.status = True, "confirmed"
    state.options_offered = ["geography_language"]
    choice = OptionChoice(slot="geography_language", letter="(a)", quote="a")
    s = run("a", Proposal(option_choice=choice), state)
    assert s.geography_language.regions == ["United States"]
    assert not s.geography_language.any_region and slot_done(s, "geography_language")


def test_delegation_of_an_unknown_slot_is_ignored() -> None:
    p = Proposal(delegated=[Delegation(slot="colour", quote="you pick")])
    assert run("Colour? you pick.", p).delegated == []


def test_an_unlocated_paper_blocks_protected_values_from_the_message() -> None:
    msg = "Here: Abstract: studies from 2000-2010. Since 2015 for mine."
    p = Proposal(
        seed_papers=[PastedPaper(opening="not in the message", closing="nor this")],
        date_range=DatesProposal(start_year=q(2015, "Since 2015")),
        subject_context=q("nurses", "mine"),
    )
    update = apply(later(), p, msg, today=TODAY)
    assert update.state.date_range.status == "empty"
    assert any("could not be located" in d for d in update.dropped)


def test_any_country_is_not_any_language() -> None:
    p = Proposal(
        geography_language=PlacesProposal(
            any_region=q(True, "any country, in English"),
            any_language=q(True, "any country, in English"),
        )
    )
    s = run("Any country, in English.", p)
    assert s.geography_language.any_region and not s.geography_language.any_language


# -- review of #1081 ------------------------------------------------------------------------------


def _offered(slot: str) -> InterviewState:
    state = later()
    state.options_offered = [slot]
    return state


def test_you_pick_beside_a_letter_is_never_a_choice() -> None:
    choice = OptionChoice(slot="geography_language", letter="c", quote="whatever you think")
    s = run(
        "You pick, whatever you think",
        Proposal(option_choice=choice),
        _offered("geography_language"),
    )
    assert s.geography_language.status == "empty" and s.delegated == ["geography_language"]


def test_the_quote_must_name_the_chosen_letter() -> None:
    wrong = OptionChoice(slot="date_range", letter="c", quote="b")
    assert (
        run("b please", Proposal(option_choice=wrong), _offered("date_range")).date_range.status
        == "empty"
    )
    inside = OptionChoice(slot="date_range", letter="b", quote="b")
    assert (
        run("maybe", Proposal(option_choice=inside), _offered("date_range")).date_range.status
        == "empty"
    )
    named = OptionChoice(slot="date_range", letter="b", quote="the last 10 years")
    s = run("the last 10 years", Proposal(option_choice=named), _offered("date_range"))
    assert s.date_range.start_year == 2017


def test_a_partial_answer_keeps_the_delegation_of_the_rest() -> None:
    p = Proposal(
        geography_language=PlacesProposal(regions=ListChange(items=[q("US", "US studies")]))
    )
    handed = p.model_copy(
        update={
            "delegated": [Delegation(slot="geography_language", quote="For languages, you pick")]
        }
    )
    s = run("US studies. For languages, you pick.", handed)
    assert s.geography_language.regions == ["US"]
    assert s.delegated == ["geography_language"]  # languages still missing, handed over
    state = later()
    state.delegated = ["geography_language"]
    s = run("US studies.", p, state)
    assert s.delegated == ["geography_language"]  # still missing languages
    both = Proposal(
        geography_language=PlacesProposal(
            regions=ListChange(items=[q("US", "US studies in English")]),
            languages=ListChange(items=[q("English", "US studies in English")]),
        )
    )
    assert run("US studies in English.", both, state).delegated == []


def test_a_seed_paper_item_leaves_a_list_unconfirmed_in_either_order() -> None:
    msg = "I care about pain. Abstract: falls in care homes. End."
    paper = PastedPaper(opening="Abstract:", closing="End.")
    for items in (
        [q("falls", "falls in care homes", "seed_paper"), q("pain", "I care about pain")],
        [q("pain", "I care about pain"), q("falls", "falls in care homes", "seed_paper")],
    ):
        p = Proposal(seed_papers=[paper], outcomes_extraction=ListChange(items=items))
        update = apply(later(), p, msg, today=TODAY)
        slot = update.state.outcomes_extraction
        assert sorted(slot.value) == ["falls", "pain"] and slot.status == "inferred_unconfirmed"
        assert not any("not in the pasted papers" in d for d in update.dropped)


def test_gates_are_due_only_when_a_confirmed_value_changes() -> None:
    two = Proposal(
        outcomes_extraction=ListChange(
            items=[q("pain", "pain and sleep"), q("sleep", "pain and sleep")]
        )
    )
    s = run("pain and sleep", two)
    assert s.outcomes_extraction.status == "confirmed" and not s.gates_due
    same = Proposal(focus_intervention=q("staffing", "on staffing"))
    s = run("on staffing", same)
    s = run("on staffing", same, s)
    assert not s.gates_due
    s = run(
        "on nurse staffing",
        Proposal(focus_intervention=q("nurse staffing", "on nurse staffing")),
        s,
    )
    assert s.gates_due


def test_a_removal_needs_its_value_in_the_quote() -> None:
    state = later()
    state.geography_language.regions, state.geography_language.status = (
        ["US", "Canada"],
        "confirmed",
    )
    wrong = Proposal(
        geography_language=PlacesProposal(
            regions=ListChange(mode="remove", items=[q("US", "Drop Canada")])
        )
    )
    assert run("Drop Canada", wrong, state).geography_language.regions == ["US", "Canada"]
    right = Proposal(
        geography_language=PlacesProposal(
            regions=ListChange(mode="remove", items=[q("Canada", "Drop Canada")])
        )
    )
    assert run("Drop Canada", right, state).geography_language.regions == ["US"]
    replace = Proposal(
        evidence_types=EvidenceProposal(
            include=ListChange(mode="replace", items=[q("surveys", "only surveys")]),
            exclude=ListChange(items=[q("case reports", "no case reports")]),
        )
    )
    s = run("only surveys, no case reports", replace, state)
    assert s.evidence_types.include == ["surveys"] and s.evidence_types.exclude == ["case reports"]


def test_any_type_clears_an_earlier_list_and_a_dropped_item_does_not_undo_it() -> None:
    state = run(
        "Only RCTs",
        Proposal(
            evidence_types=EvidenceProposal(include=ListChange(items=[q("RCTs", "Only RCTs")]))
        ),
    )
    any_type = Proposal(evidence_types=EvidenceProposal(unrestricted=q(True, "Any type of study")))
    s = run("Any type of study", any_type, state)
    assert s.evidence_types.unrestricted and s.evidence_types.include == []
    mixed = Proposal(
        evidence_types=EvidenceProposal(
            unrestricted=q(True, "Any type of study"),
            include=ListChange(items=[q("cohorts", "cohort studies")]),  # not said: dropped
        )
    )
    s = run("Any type of study", mixed, state)
    assert s.evidence_types.unrestricted and s.evidence_types.include == []


def test_protected_values_in_the_opening_message_are_confirmed_at_once() -> None:
    p = Proposal(date_range=DatesProposal(start_year=q(2015, "Since 2015")))
    s = apply(InterviewState(), p, "Since 2015, nurses.", today=TODAY).state
    assert s.date_range.status == "confirmed"  # decisions/1078.md: checked words, not a guess


def test_a_new_start_after_an_older_end_clears_the_end() -> None:
    state = later()
    state.date_range.start_year, state.date_range.end_year = 2000, 2010
    state.date_range.status = "confirmed"
    p = Proposal(date_range=DatesProposal(start_year=q(0, "the last 10 years")))
    update = apply(state, p, "the last 10 years", today=TODAY)
    assert (update.state.date_range.start_year, update.state.date_range.end_year) == (2017, None)
    assert any("earlier end year no longer holds" in d for d in update.dropped)


def test_an_unlocated_paper_leaves_unprotected_values_unconfirmed() -> None:
    p = Proposal(
        seed_papers=[PastedPaper(opening="not here", closing="nor here")],
        focus_intervention=q("staffing", "on staffing"),
    )
    assert run("A paper on staffing.", p).focus_intervention.status == "inferred_unconfirmed"


def test_answering_a_delegated_text_slot_ends_the_delegation() -> None:
    state = later()
    state.delegated = ["focus_intervention"]
    s = run("on staffing", Proposal(focus_intervention=q("staffing", "on staffing")), state)
    assert s.delegated == []


# -- review of #1081, round 2 ---------------------------------------------------------------------


def test_a_delegation_in_the_message_survives_an_answer_in_it() -> None:
    p = Proposal(
        date_range=DatesProposal(start_year=q(2015, "Since 2015")),
        delegated=[Delegation(slot="date_range", quote="Actually, you pick the years")],
    )
    s = run("Since 2015. Actually, you pick the years.", p)
    assert "date_range" in s.delegated


def test_a_letter_counts_only_as_a_clear_choice() -> None:
    def pick(message: str, letter: str, quote: str) -> str:
        choice = OptionChoice(slot="date_range", letter=letter, quote=quote)
        return run(
            message, Proposal(option_choice=choice), _offered("date_range")
        ).date_range.status

    assert pick("Only a few years", "a", "a few years") == "empty"
    assert pick("Not b", "b", "b") == "empty"
    assert pick("What does b mean?", "b", "b") == "empty"
    assert pick("Not the last 10 years", "b", "the last 10 years") == "empty"
    assert pick("Option b please", "b", "Option b please") == "confirmed"
    assert pick("(b)", "b", "(b)") == "confirmed"


def test_an_unlocated_paper_blocks_options_and_confirmed_values() -> None:
    state = _offered("date_range")
    state.focus_intervention.value, state.focus_intervention.status = "telehealth", "confirmed"
    state.outcomes_extraction.value, state.outcomes_extraction.status = ["pain"], "confirmed"
    p = Proposal(
        seed_papers=[PastedPaper(opening="not here", closing="nor here")],
        option_choice=OptionChoice(slot="date_range", letter="a", quote="a"),
        focus_intervention=q("staffing", "staffing levels"),
        outcomes_extraction=ListChange(items=[q("falls", "falls")]),
    )
    s = run("a. Abstract: staffing levels and falls.", p, state)
    assert s.date_range.status == "empty"
    assert s.focus_intervention.value == "telehealth" and s.outcomes_extraction.value == ["pain"]


def test_backwards_years_clear_the_older_year_or_restore_all_fields() -> None:
    state = later()
    state.date_range.start_year, state.date_range.status = 2010, "confirmed"
    s = run(
        "Actually, up to 2005",
        Proposal(date_range=DatesProposal(end_year=q(2005, "up to 2005"))),
        state,
    )
    assert (s.date_range.start_year, s.date_range.end_year) == (None, 2005)
    state = later()
    state.date_range.unrestricted, state.date_range.status = True, "confirmed"
    both = Proposal(
        date_range=DatesProposal(
            start_year=q(2020, "2020 to 2010"), end_year=q(2010, "2020 to 2010")
        )
    )
    s = run("2020 to 2010", both, state)
    assert s.date_range.unrestricted and s.date_range.start_year is None and not s.gates_due
    state = later()
    state.date_range.start_year, state.date_range.end_year, state.date_range.status = (
        2000,
        2010,
        "confirmed",
    )
    unquoted = Proposal(
        date_range=DatesProposal(
            start_year=q(0, "the last 10 years"), end_year=q(2027, "the last 10 years")
        )
    )
    s = run("the last 10 years", unquoted, state)
    assert (s.date_range.start_year, s.date_range.end_year) == (2017, None)


# -- review of #1081, round 3 ---------------------------------------------------------------------


def _pick(message: str, letter: str, quote: str) -> str:
    choice = OptionChoice(slot="date_range", letter=letter, quote=quote)
    return run(message, Proposal(option_choice=choice), _offered("date_range")).date_range.status


def test_the_persons_clause_decides_a_letter_not_the_short_quote() -> None:
    assert _pick("Only a few years", "a", "a") == "empty"
    assert _pick("Maybe. Not b.", "b", "b") == "empty"
    assert _pick("Maybe. What does b mean?", "b", "b") == "empty"
    assert _pick("b please", "b", "b") == "confirmed"


def test_an_option_in_its_own_words_counts_even_with_a_no_in_them() -> None:
    assert _pick("No limit on years", "a", "No limit on years") == "confirmed"


def test_a_short_no_limit_quote_cannot_hide_a_limit_after_it() -> None:
    def places(message: str, **fields: Quoted) -> InterviewState:
        return run(message, Proposal(geography_language=PlacesProposal(**fields)))

    s = places("Any country except China.", any_region=q(True, "Any country"))
    assert not s.geography_language.any_region
    s = places("Any country, in English.", any_language=q(True, "Any"))
    assert not s.geography_language.any_language
    s = places("Any country, in English.", any_region=q(True, "Any country"))
    assert s.geography_language.any_region


def test_a_quote_cannot_start_inside_a_number() -> None:
    p = Proposal(resources=ResourcesProposal(deadline_weeks=q(2, "2 weeks")))
    assert run("We have 12 weeks", p).resources.deadline_weeks is None


def test_a_negated_item_is_not_included() -> None:
    p = Proposal(
        geography_language=PlacesProposal(regions=ListChange(items=[q("US", "US studies")]))
    )
    assert run("No US studies", p).geography_language.regions == []
    excl = Proposal(
        evidence_types=EvidenceProposal(
            exclude=ListChange(items=[q("case reports", "no case reports")])
        )
    )
    assert run("no case reports", excl).evidence_types.exclude == ["case reports"]


def test_a_self_contradicting_date_message_confirms_nothing() -> None:
    p = Proposal(
        date_range=DatesProposal(
            unrestricted=q(True, "any year"),
            start_year=q(2020, "2020 to 2010"),
            end_year=q(2010, "2020 to 2010"),
        )
    )
    assert run("any year, 2020 to 2010", p).date_range.status == "empty"
