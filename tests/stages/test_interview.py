"""Scoping as a conversation (H1-8a): the interview, drafting from it, and revising by talking."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.attachments import add_attachment
from literate.core.flow import ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.models import ChatMessage, Event
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.skills import method_for
from literate.stages.interview import (
    ANSWER_EDITED,
    CHECK_IN_QUESTION,
    CONFIRM_REPLY,
    EDIT_NOTE,
    OPENED,
    OPENING_MESSAGES,
    OPENING_QUESTION,
    READY_NOTE,
    SUMMARY_EDITED,
    UNDERSTOOD,
    EditError,
    _asks_for_advice,
    chat_view,
    confirm_answer,
    conversation_text,
    edit_understanding,
    interview_ready,
    latest_understanding,
    must_check_in,
    open_interview,
    pending_question,
    question_limit,
    questions_asked,
    scoping_interview,
)
from literate.stages.scoping import revise_scoping, run_scoping, start_revision
from tests.stages.test_scoping import _output

HUMAN = "dana"


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _said(question: str, ready: bool = False, **understood: str) -> FakeTurn:
    """An interview reply: "Noted." then ``question``; ``understood`` becomes the summary."""
    items = [
        {"label": k.replace("_", " ").capitalize(), "value": v, "quote": ""}
        for k, v in understood.items()
    ]
    return FakeTurn.final(
        {
            "confirm": "Noted.",
            "confirm_quote": "",
            "why": "",
            "example": "",
            "question": question,
            "understanding": items,
            "ready": ready,
        }
    )


def _talk(flow: ProjectFlow, tracker: CostTracker, text: str, turn: FakeTurn) -> Any:
    runtime = FakeRuntime([turn], tracker)
    return scoping_interview(flow, runtime, tracker, text), runtime


def test_an_interview_turn_asks_and_records_the_summary(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    events_before = len(flow.store.read("events"))
    reply, runtime = _talk(
        flow,
        tracker,
        "I want to position a benchmark against prior work.",
        _said("Which years should count?", purpose="Position a new benchmark"),
    )
    # the agent restates the answer and holds its next question until the person agrees
    assert reply.ok and reply.reply == "Noted. Is that right?" and not reply.ready
    assert reply.pending == "Which years should count?"
    assert [(i.label, i.value) for i in reply.understanding] == [
        ("Purpose", "Position a new benchmark")
    ]
    chat = flow.store.read("chat")
    assert [(m.role, m.text, m.stage) for m in chat] == [
        ("user", "I want to position a benchmark against prior work.", "scoping"),
        ("agent", "Noted. Is that right?", "scoping"),
    ]
    assert flow.store.list_versions("protocol") == []  # never drafts
    assert flow.machine.status == "not_started"  # no stage moved
    kinds = [e.kind for e in flow.store.read("events")][events_before:]
    assert UNDERSTOOD in kinds and not any(k.startswith("stage.") for k in kinds)
    assert "interview" in runtime.tasks[0].system


def test_the_interview_sees_the_conversation_and_documents(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    add_attachment(flow.store, "plan.md", b"Who Knew What: a who-was-told ledger.", by=HUMAN)
    _talk(flow, tracker, "Benchmarks for multi-party QA.", _said("Years?", topic="Multi-party QA"))
    reply, runtime = _talk(
        flow, tracker, "2020 to date.", _said("Sources?", ready=True, years="2020 to date")
    )
    task = runtime.tasks[0]
    assert [m.content for m in task.messages] == [
        "Benchmarks for multi-party QA.",
        "Noted. Is that right?",
        "2020 to date.",
    ]
    assert "## plan.md\nWho Knew What" in task.system
    assert "# What you have understood so far\n- Topic: Multi-party QA" in task.system
    assert reply.ready and interview_ready(flow.store)
    assert [i.value for i in latest_understanding(flow.store)] == ["2020 to date"]


def test_drafting_reads_the_conversation(flow: ProjectFlow, tracker: CostTracker) -> None:
    _talk(flow, tracker, "Benchmarks for multi-party QA.", _said("Years?", topic="Multi-party QA"))
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker)
    outcome = run_scoping(flow, runtime, tracker, request="Draft it now.")
    assert outcome.ok
    first = runtime.tasks[0].messages[0].content
    assert "Person: Benchmarks for multi-party QA.\nYou: Noted. Is that right?" in first
    assert first.count("Draft it now.") == 1  # the request, read once
    assert "What you understood in the interview:\n- Topic: Multi-party QA" in first
    assert conversation_text(flow.store) is not None


def test_no_conversation_adds_nothing(flow: ProjectFlow) -> None:
    assert conversation_text(flow.store) is None


def test_the_interview_is_only_before_a_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    assert flow.machine.status == "awaiting_review"
    chat_before = len(flow.store.read("chat"))
    with pytest.raises(TransitionError, match="revise the draft"):
        _talk(flow, tracker, "Add 2019.", _said("ok"))
    assert len(flow.store.read("chat")) == chat_before


def test_a_failed_turn_says_why_in_the_chat(flow: ProjectFlow, tracker: CostTracker) -> None:
    reply, _ = _talk(flow, tracker, "Hello", FakeTurn.final({"reply": ""}))
    assert not reply.ok and reply.stop_reason == "invalid_output"
    assert flow.store.read("chat")[-1].role == "system"
    assert latest_understanding(flow.store) == ()


def test_revise_sends_back_and_drafts_the_next_version(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    runtime = FakeRuntime([FakeTurn.final(_output(review_question="Revised?"))], tracker)
    outcome = revise_scoping(flow, runtime, tracker, "2020 to date; every dataset.", HUMAN)
    assert outcome.ok and outcome.protocol_version == 2
    assert flow.machine.status == "awaiting_review"
    sent = [e for e in flow.store.read("events") if e.kind.endswith("send_back")]
    assert len(sent) == 1 and sent[0].by == HUMAN
    assert sent[0].data["note"] == "2020 to date; every dataset."
    task = runtime.tasks[0]
    assert "2020 to date; every dataset." in task.system  # the note from the reviewer
    assert "2020 to date; every dataset." in task.messages[0].content  # and the request


def test_revise_is_only_for_a_person_and_a_draft_awaiting_review(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    with pytest.raises(TransitionError, match="only a draft awaiting review"):
        start_revision(flow, "more", HUMAN)
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    with pytest.raises(ApprovalError):
        start_revision(flow, "more", "agent")
    assert flow.machine.status == "awaiting_review"


def test_placeholders_are_not_understood(flow: ProjectFlow, tracker: CostTracker) -> None:
    reply, _ = _talk(
        flow,
        tracker,
        "Benchmarks.",
        _said(
            "Years?",
            topic="Multi-party QA",
            years="Not specified yet.",
            languages="unknown",
            setting="NA hospitals",
            exclude="Unknown-provenance datasets",
            before="None yet published before 2018",
        ),
    )
    kept = ["Topic", "Setting", "Exclude", "Before"]  # real answers that start like a placeholder
    assert [i.label for i in reply.understanding] == kept
    assert [i.label for i in latest_understanding(flow.store)] == kept


def test_the_interview_is_refused_elsewhere(tmp_path: Path, tracker: CostTracker) -> None:
    early = ProjectFlow.create(tmp_path / "early", "early", "Early", "scoping")  # at project
    with pytest.raises(TransitionError, match="the project is at 'project'"):
        scoping_interview(early, FakeRuntime([], tracker), tracker, "hello")
    assert early.store.read("chat") == []


def test_the_agents_see_the_last_fifty_scoping_messages(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    for n in range(60):
        flow.store.append("chat", ChatMessage(role="user", text=f"m{n}", stage="scoping"))
    flow.store.append("chat", ChatMessage(role="user", text="elsewhere", stage="gather"))
    _, runtime = _talk(flow, tracker, "latest", _said("ok?"))
    contents = [m.content for m in runtime.tasks[0].messages]
    assert contents[0] == "m10" and contents[-1] == "latest" and len(contents) == 51
    assert "elsewhere" not in contents
    text = conversation_text(flow.store)
    # after the turn, the last 50 are m12..m59, the message and the restatement
    assert text is not None and "Person: m11\n" not in text and "Person: m12\n" in text


def test_a_revised_draft_says_so_in_the_chat(flow: ProjectFlow, tracker: CostTracker) -> None:
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    revise_scoping(
        flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker, "Add 2019.", HUMAN
    )
    texts = [m.text for m in flow.store.read("chat")]
    assert "Draft v2 of the protocol is ready for you to read." in texts
    assert "Draft v1 of the protocol is ready for you to read." not in texts


# ---- H1-9a: research questions, one question a turn, 10 then up to 5 more ------------------------


def _ask(flow: ProjectFlow, tracker: CostTracker, times: int) -> None:
    for n in range(times):
        reply, _ = _talk(flow, tracker, f"answer {n}", _said(f"Question {n}?"))
        assert reply.ok and not reply.ready


def _check_in(flow: ProjectFlow, tracker: CostTracker, text: str = "No, not yet.") -> Any:
    reply, runtime = _talk(flow, tracker, text, _said("Do I have enough to draft now?", ready=True))
    assert reply.ok and reply.ready
    return reply, runtime


def test_the_prompt_aims_at_research_questions_extraction_and_gaps(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _, runtime = _talk(flow, tracker, "Benchmarks.", _said("What will you use the review for?"))
    system = runtime.tasks[0].system
    words = " ".join(system.split())  # the prompt is wrapped
    for asked_for in ("the research questions", "what to extract from each paper", "the gaps"):
        assert asked_for in words
    assert "Ask one question per turn" in words and "checklist" in words
    assert "at most 10 questions" in words and "at most 5 more" in words
    assert "# Questions so far\nYou have asked 0 of at most 10 questions." in system


def test_each_turn_records_whether_it_asked(flow: ProjectFlow, tracker: CostTracker) -> None:
    _ask(flow, tracker, 2)
    reply, _ = _check_in(flow, tracker, "That is all.")
    assert (reply.questions_asked, reply.question_limit) == (2, 10)  # a check-in is not counted
    asked = [e.data["asked"] for e in flow.store.read("events") if e.kind == UNDERSTOOD]
    assert asked == [True, True, False]
    assert questions_asked(flow.store) == 2 and not must_check_in(flow.store)


def test_after_ten_questions_the_next_turn_must_check_in(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _ask(flow, tracker, 10)
    assert questions_asked(flow.store) == 10 and must_check_in(flow.store)
    # an 11th question first is corrected; the check-in that follows is accepted
    runtime = FakeRuntime(
        [_said("Question 11?"), _said("Do I have enough to draft now?", ready=True)], tracker
    )
    reply = scoping_interview(flow, runtime, tracker, "answer 9")
    assert reply.ok and reply.ready
    assert reply.reply == "Noted.\n\n" + CHECK_IN_QUESTION
    assert "You must now ask whether you have enough to draft" in runtime.tasks[0].system
    assert (reply.questions_asked, reply.question_limit) == (10, 15)


def test_a_question_instead_of_the_check_in_fails_the_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _ask(flow, tracker, 10)
    runtime = FakeRuntime([_said(f"Question {n}?") for n in range(11, 20)], tracker)
    reply = scoping_interview(flow, runtime, tracker, "answer 9")
    assert not reply.ok and reply.stop_reason == "invalid_output"
    assert (reply.questions_asked, reply.question_limit) == (10, 10)
    assert flow.store.read("chat")[-1].role == "system"  # the reason, in the chat
    assert must_check_in(flow.store)  # still owed


def test_five_more_after_the_check_in_then_only_check_ins(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _ask(flow, tracker, 10)
    _check_in(flow, tracker)
    assert not must_check_in(flow.store) and question_limit(flow.store) == 15
    _, runtime = _talk(flow, tracker, "No, ask more.", _said("Question 11?"))
    assert "you may ask 5 more, then you must offer to draft" in runtime.tasks[0].system
    _ask(flow, tracker, 4)
    assert questions_asked(flow.store) == 15 and must_check_in(flow.store)
    reply, runtime = _check_in(flow, tracker, "answer 15")
    assert "You may not ask more" in runtime.tasks[0].system
    assert must_check_in(flow.store)  # and every turn after it, whatever the person says
    refused = scoping_interview(
        flow, FakeRuntime([_said("Question 16?")] * 9, tracker), tracker, "No."
    )
    assert not refused.ok and questions_asked(flow.store) == 15


def test_an_early_check_in_does_not_add_questions(flow: ProjectFlow, tracker: CostTracker) -> None:
    _ask(flow, tracker, 3)
    _check_in(flow, tracker)  # before the limit: the person says no, the interview goes on
    _ask(flow, tracker, 7)
    assert questions_asked(flow.store) == 10 and question_limit(flow.store) == 10
    assert must_check_in(flow.store)


def test_turns_recorded_before_the_count_count_by_ready(flow: ProjectFlow) -> None:
    for ready in (False, False, True):
        flow.store.append(
            "events",
            Event(
                kind=UNDERSTOOD,
                stage="scoping",
                by="scoping-agent",
                data={"understanding": [], "ready": ready},
            ),
        )
    assert questions_asked(flow.store) == 2


def test_a_forced_check_in_asks_the_fixed_question(
    flow: ProjectFlow, tracker: CostTracker, tmp_path: Path
) -> None:
    _ask(flow, tracker, 10)
    # ready, but worded as an 11th question: the person sees the check-in, not the question
    reply, _ = _talk(flow, tracker, "answer 9", _said("Which databases?", ready=True))
    assert reply.ok and reply.reply == "Noted.\n\n" + CHECK_IN_QUESTION
    assert [m.text for m in flow.store.read("chat")[-2:]] == [
        "Noted.",
        "Do I have enough to draft the protocol now, or is there anything else worth adding?",
    ]
    # a check-in the agent chooses before the limit keeps its own words
    early_flow = ProjectFlow.create(tmp_path / "early", "early", "Early", "scoping")
    early_flow.approve("project", by=HUMAN)
    early_tracker = CostTracker(early_flow.store, budget_usd=5.0)
    early, _ = _talk(early_flow, early_tracker, "hi", _said("Shall I draft?", ready=True))
    assert early.reply == "Noted.\n\nShall I draft?"


@pytest.mark.parametrize(("review_type", "framework"), [("scoping", "PCC"), ("systematic", "PICO")])
def test_the_interview_follows_the_method_for_the_review_type(
    tmp_path: Path, review_type: str, framework: str
) -> None:
    flow = ProjectFlow.create(tmp_path, "typed", "Typed review", review_type)
    flow.approve("project", by=HUMAN)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    _, runtime = _talk(flow, tracker, "Tutoring chatbots.", _said("Which learners?"))
    system = runtime.tasks[0].system
    assert "# Method\n" + method_for(review_type, "interview") in system
    assert f"## Framework: {framework}" in system


def test_the_interview_opens_with_the_purpose_question(flow: ProjectFlow) -> None:
    assert open_interview(flow) == OPENING_MESSAGES
    chat = flow.store.read("chat")
    # short messages, one at a time: a greeting, the question, then the options
    assert [(m.role, m.stage, m.text) for m in chat] == [
        ("agent", "scoping", text) for text in OPENING_MESSAGES
    ]
    assert OPENING_QUESTION in OPENING_MESSAGES
    assert all(len(text.split()) <= 25 for text in OPENING_MESSAGES)
    assert [e.kind for e in flow.store.read("events")].count(OPENED) == 1
    # it is the interview's first question, with nothing understood yet
    assert questions_asked(flow.store) == 1
    assert latest_understanding(flow.store) == ()
    assert not interview_ready(flow.store)
    # posted once: calling again changes nothing
    assert open_interview(flow) is None
    assert len(flow.store.read("chat")) == len(OPENING_MESSAGES)


def test_the_next_turn_sees_the_opening_question(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    _reply, runtime = _talk(flow, tracker, "A section of a NIST report.", _said("Which question?"))
    messages = runtime.tasks[0].messages
    assert [(m.role, m.content) for m in messages[:3]] == [
        ("assistant", text) for text in OPENING_MESSAGES
    ]
    assert messages[3].content == "A section of a NIST report."
    assert "You have asked 1 of at most 10 questions." in runtime.tasks[0].system


def test_no_opening_question_once_the_person_has_written(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    flow.store.append("chat", ChatMessage(role="user", text="Hello", stage="scoping"))
    assert open_interview(flow) is None
    assert all(m.text != OPENING_QUESTION for m in flow.store.read("chat"))


def test_no_opening_question_after_an_interview_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _talk(flow, tracker, "Benchmarks for long context.", _said("Which years?"))
    assert open_interview(flow) is None


def test_no_opening_question_outside_a_fresh_scoping(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    assert open_interview(flow) is None  # still at the settings step
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    assert open_interview(flow) is None  # a draft is under way
    assert flow.store.read("chat") == []


def test_correcting_an_earlier_answer_goes_on_without_rewinding(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?", purpose="Blog post"))
    confirm_answer(flow)
    _talk(flow, tracker, "How agents tip over.", _said("Which agents?", research_question="Tip"))
    confirm_answer(flow)
    assert questions_asked(flow.store) == 3
    _, runtime = _talk(
        flow,
        tracker,
        "Actually, my first answer: it is for a NIST report.",
        _said("Which agents?", purpose="NIST report", research_question="Tip"),
    )
    # the agent sees the whole conversation, the correction last, and is told how to handle it
    contents = [m.content for m in runtime.tasks[0].messages]
    assert "A blog post." in contents and contents[-1].startswith("Actually")
    assert "changes anything they said earlier" in runtime.tasks[0].system
    # nothing is hidden or rewound: the chat runs on, and the summary takes the correction
    texts = [m.text for m in flow.store.read("chat")]
    assert texts[-2:] == [
        "Actually, my first answer: it is for a NIST report.",
        "Noted. Is that right?",
    ]
    assert ("Purpose", "NIST report") in [
        (i.label, i.value) for i in latest_understanding(flow.store)
    ]
    # the question asked again after the correction is not a new one
    assert questions_asked(flow.store) == 3
    assert confirm_answer(flow) == "Which agents?"


def test_a_reworded_question_after_a_correction_counts(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    _talk(flow, tracker, "No, a report.", _said("Main  question"))  # the same, spacing aside
    assert questions_asked(flow.store) == 2
    _talk(flow, tracker, "For NIST.", _said("Who reads it?"))
    assert questions_asked(flow.store) == 3


def test_the_next_question_waits_for_the_persons_yes(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    reply, _ = _talk(flow, tracker, "A NIST report.", _said("Main question?", purpose="NIST"))
    assert reply.pending == "Main question?"
    assert pending_question(flow.store) == "Main question?"
    assert flow.store.read("chat")[-1].text == "Noted. Is that right?"
    # yes: the held question is posted, with no model call, once
    assert confirm_answer(flow) == "Main question?"
    # the person's yes shows in the chat as theirs, then the question
    assert [(m.role, m.text) for m in flow.store.read("chat")[-2:]] == [
        ("user", "Yes, that's right."),
        ("agent", "Main question?"),
    ]
    assert pending_question(flow.store) is None and confirm_answer(flow) is None
    assert questions_asked(flow.store) == 2  # the opening and the held question


def test_a_correction_typed_instead_of_yes_is_a_new_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A NIST report.", _said("Main question?"))
    _, runtime = _talk(flow, tracker, "No, a journal paper.", _said("Main question?"))
    # the agent sees its restatement and the correction; the old held question is dropped
    assert [m.content for m in runtime.tasks[0].messages][-3:] == [
        "A NIST report.",
        "Noted. Is that right?",
        "No, a journal paper.",
    ]
    assert pending_question(flow.store) == "Main question?"  # the new turn's own question
    assert confirm_answer(flow) == "Main question?"
    assert [m.text for m in flow.store.read("chat")].count("Main question?") == 1


def test_a_check_in_asks_at_once(flow: ProjectFlow, tracker: CostTracker) -> None:
    reply, _ = _talk(flow, tracker, "That is all.", _said("Shall I draft?", ready=True))
    assert reply.pending is None and reply.reply == "Noted.\n\nShall I draft?"
    assert pending_question(flow.store) is None


def test_each_summary_line_quotes_the_persons_own_words(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "It is for a NIST report,  read by policy staff.", _said("Main question?"))
    confirm_answer(flow)
    turn = FakeTurn.final(
        {
            "confirm": "Noted.",
            "confirm_quote": "",
            "why": "",
            "example": "",
            "question": "Which years?",
            "understanding": [
                # found, though the agent changed the case and the spacing: kept as written
                {
                    "label": "Purpose",
                    "value": "NIST report",
                    "quote": '"it is for a NIST report, read"',
                },
                # the agent's own wording: dropped, the line stays
                {"label": "Audience", "value": "Policy staff", "quote": "policy makers at NIST"},
                # the person's yes is not an answer
                {"label": "Agreed", "value": "Yes", "quote": "Yes, that's right."},
            ],
            "ready": False,
        }
    )
    _, runtime = _talk(flow, tracker, "How agents tip over.", turn)
    quotes = {i.label: i.quote for i in latest_understanding(flow.store)}
    assert quotes == {"Purpose": "It is for a NIST report, read", "Audience": "", "Agreed": ""}
    # the next turn's agent reads the quote with the line
    _, runtime = _talk(flow, tracker, "Since 2020.", _said("Which agents?"))
    assert '- Purpose: NIST report (the person said: "It is for a NIST report, read")' in (
        runtime.tasks[0].system
    )


def test_the_restatement_carries_the_persons_words(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    turn = FakeTurn.final(
        {
            "confirm": "You want a field map.",
            "confirm_quote": "check what has been done",
            "why": "",
            "example": "",
            "question": "Main question?",
            "understanding": [],
            "ready": False,
        }
    )
    _talk(flow, tracker, "I want to check what has been done in this field.", turn)
    said = flow.store.read("chat")[-1]
    assert said.text == "You want a field map. Is that right?"
    assert said.quote == "check what has been done"
    # a quote not in the person's words is left off
    turn = FakeTurn.final(
        {
            "confirm": "A NIST report.",
            "confirm_quote": "for NIST policy staff",
            "why": "",
            "example": "",
            "question": "Main question?",
            "understanding": [],
            "ready": False,
        }
    )
    _talk(flow, tracker, "No, a report.", turn)
    assert flow.store.read("chat")[-1].quote is None


def test_the_person_edits_a_summary_line_and_the_agent_keeps_it(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?", purpose="Blog post", years="2020"))
    items = edit_understanding(flow, "Purpose", "A NIST report section", by=HUMAN)
    assert [(i.label, i.value, i.edited) for i in items] == [
        ("Purpose", "A NIST report section", True),
        ("Years", "2020", False),
    ]
    assert latest_understanding(flow.store) == items
    (edit,) = [e for e in flow.store.read("events") if e.kind == SUMMARY_EDITED]
    assert edit.by == HUMAN and edit.data["previous"] == "Blog post"
    assert pending_question(flow.store) == "Main question?"  # an edit does not move the interview
    # the agent is told the line is the person's, and it stays marked while the agent keeps it
    _, runtime = _talk(
        flow,
        tracker,
        "Yes.",
        _said("Which agents?", purpose="A NIST report section", years="2020"),
    )
    assert "- Purpose: A NIST report section (written by the person" in runtime.tasks[0].system
    assert [i.edited for i in latest_understanding(flow.store)] == [True, False]
    # a new line, and an empty value removes one
    edit_understanding(flow, "Audience", "Policy staff", by=HUMAN)
    items = edit_understanding(flow, "Years", "", by=HUMAN)
    assert [i.label for i in items] == ["Purpose", "Audience"]
    with pytest.raises(ValueError):
        edit_understanding(flow, "Years", "2021", by=" ")


def test_a_reply_with_nothing_new_gets_the_question_at_once(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "Agents breaking rules.", _said("Main question?"))
    confirm_answer(flow)
    options = "Which is closest?\n1. Which methods detect it?\n2. When do agents switch?"
    turn = FakeTurn.final(
        {
            "confirm": "",
            "confirm_quote": "not really",
            "why": "",
            "example": "",
            "question": options,
            "understanding": [],
            "ready": False,
        }
    )
    reply, runtime = _talk(flow, tracker, "not really", turn)
    # no restatement of a no, nothing held: the options come at once, without a quote
    assert reply.pending is None and reply.reply == options
    assert pending_question(flow.store) is None
    last = flow.store.read("chat")[-1]
    assert (last.role, last.text, last.quote) == ("agent", options, None)
    assert "never restate a no" in runtime.tasks[0].system
    assert "numbered line" in runtime.tasks[0].system


def test_each_question_says_why_and_gives_an_example(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    turn = FakeTurn.final(
        {
            "confirm": "A dissertation chapter.",
            "confirm_quote": "",
            "question": "What should the review answer?\n- the main question\n- up to three more",
            "why": "The questions decide what every paper is read for.",
            "example": "For example: How do agents switch from following rules to breaking them?",
            "understanding": [],
            "ready": False,
        }
    )
    _talk(flow, tracker, "A dissertation chapter.", turn)
    restated = flow.store.read("chat")[-1]
    assert restated.why is None and restated.example is None  # the restatement is not asked
    # the held question keeps its explanation when the person says yes
    confirm_answer(flow)
    asked = flow.store.read("chat")[-1]
    assert asked.text.startswith("What should the review answer?")
    assert asked.why == "The questions decide what every paper is read for."
    assert asked.example == "How do agents switch from following rules to breaking them?"


def test_changing_an_earlier_answer_keeps_the_conversation_going(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?", purpose="Blog post"))
    confirm_answer(flow)
    _talk(flow, tracker, "How agents tip over.", _said("Which agents?"))
    confirm_answer(flow)
    first = next(m for m in flow.store.read("chat") if m.text == "A blog post.")
    before = len(flow.store.read("chat"))

    runtime = FakeRuntime([_said("Which agents?", purpose="NIST report")], tracker)
    reply = scoping_interview(flow, runtime, tracker, "A NIST report.", edit=first.time)
    assert reply.ok
    # the agent is told what changed, after the whole conversation
    told = runtime.tasks[0].messages[-1].content
    assert "A blog post." in told and "A NIST report." in told
    assert "How agents tip over." in [m.content for m in runtime.tasks[0].messages]
    # nothing is cut: a note and the agent's reply follow at the end
    shown = chat_view(flow.store)
    assert len(shown) == before + 2
    assert shown[before].text == f"{EDIT_NOTE}“A NIST report.”"
    # the answer shows its new wording, marked as edited; the log keeps the old
    changed = next(m for m in shown if m.time == first.time)
    assert (changed.text, changed.edited_from) == ("A NIST report.", "A blog post.")
    assert "A blog post." in [m.text for m in flow.store.read("chat")]
    (event,) = [e for e in flow.store.read("events") if e.kind == ANSWER_EDITED]
    assert event.data["previous"] == "A blog post."
    # the question asked again is not a new one
    assert questions_asked(flow.store) == 3
    # it can be changed again, from its new wording
    runtime = FakeRuntime([_said("Which agents?")], tracker)
    scoping_interview(flow, runtime, tracker, "A NIST report chapter.", edit=first.time)
    assert "“A NIST report.”" in runtime.tasks[0].messages[-1].content
    assert next(m for m in chat_view(flow.store) if m.time == first.time).text == (
        "A NIST report chapter."
    )


def test_only_the_persons_answers_can_be_changed(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    confirm_answer(flow)
    chat = flow.store.read("chat")
    agent = next(m for m in chat if m.role == "agent")
    yes = next(m for m in chat if m.text == CONFIRM_REPLY)
    before = (len(flow.store.read("chat")), len(flow.store.read("events")))
    for when in (agent.time, yes.time):
        with pytest.raises(EditError):
            scoping_interview(flow, FakeRuntime([], tracker), tracker, "x", edit=when)
    assert (len(flow.store.read("chat")), len(flow.store.read("events"))) == before


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("Anything you recommend", True),
        ("What would you suggest?", True),
        ("up to you", True),
        ("I recommend English only", False),
        ("Since 2020, English only", False),
    ],
)
def test_a_request_for_advice_is_recognised(text: str, asks: bool) -> None:
    assert _asks_for_advice(text) is asks


def test_asked_for_a_recommendation_the_agent_gives_one(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "Rule-breaking agents.", _said("Which years and languages?"))
    confirm_answer(flow)
    options = {
        "confirm": "",
        "confirm_quote": "",
        "question": "Which limit?\n1. Since 2018.\n2. Since 2020.",
        "why": "",
        "example": "",
        "understanding": [],
        "ready": False,
    }
    pick = {
        **options,
        "confirm": "I'd use 2020 onward, English only: that is when LLM agents appear.",
        "question": "Which kinds of agents should count?",
        "understanding": [{"label": "Context", "value": "2020 onward, English", "quote": ""}],
    }
    # a list of options instead of a recommendation is sent back; the recommendation is posted
    runtime = FakeRuntime([FakeTurn.final(options), FakeTurn.final(pick)], tracker)
    reply = scoping_interview(flow, runtime, tracker, "Anything you recommend")
    assert reply.ok
    assert "# The person asked for your recommendation" in runtime.tasks[0].system
    assert "Which years and languages?" in runtime.tasks[0].system  # the question to answer
    assert flow.store.read("chat")[-1].text == (
        "I'd use 2020 onward, English only: that is when LLM agents appear. Shall we go with that?"
    )
    assert pending_question(flow.store) == "Which kinds of agents should count?"


def test_answering_the_check_in_ends_the_asking(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    _talk(flow, tracker, "That is all I have.", _said("Shall I draft?", ready=True))
    assert flow.store.read("chat")[-1].text == "Shall I draft?"
    # the person answers the check-in: the agent says it has enough, and does not ask again
    reply, _ = _talk(flow, tracker, "yes", _said("Do I have enough?", ready=True))
    assert reply.ready and reply.pending is None
    assert flow.store.read("chat")[-1].text == READY_NOTE
    reply, _ = _talk(flow, tracker, "there is nothing to add", _said("Enough?", ready=True))
    assert flow.store.read("chat")[-1].text == READY_NOTE


def test_a_quote_of_the_whole_last_message_is_left_off(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    turn = FakeTurn.final(
        {
            "confirm": "A NIST report.",
            "confirm_quote": "for a NIST report",
            "question": "Main question?",
            "why": "",
            "example": "",
            "understanding": [],
            "ready": False,
        }
    )
    _talk(flow, tracker, "For a NIST report.", turn)
    assert flow.store.read("chat")[-1].quote is None
