"""Scoping as a conversation (H1-8a): the interview, drafting from it, and revising by talking."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from literate.core.attachments import add_attachment
from literate.core.decisions import DecisionError
from literate.core.flow import ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.models import ChatMessage, Event
from literate.runtime.base import submission_problem
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.skills import method_for
from literate.stages.interview import (
    _ADVICE_RULES,
    _AFTER_CHECK_IN_RULES,
    _CHECK_IN_RULES,
    ANSWER_EDITED,
    CHECK_IN_QUESTION,
    CONFIRM_REPLY,
    CONFIRMED,
    EDIT_NOTE,
    MAX_QUOTE,
    OFFER_TO_DRAFT,
    OPENED,
    OPENING_MESSAGES,
    OPENING_QUESTION,
    SUMMARY_EDITED,
    UNDERSTOOD,
    EditError,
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
    return _turn("Noted.", question, ready, understanding=items)


def _turn(confirm: str, question: str, ready: bool = False, **more: Any) -> FakeTurn:
    """An interview reply with every field of the output; ``more`` replaces any of them."""
    output = {
        "asked_for_view": False,
        "confirm": confirm,
        "confirm_quote": "",
        "question": question,
        "why": "",
        "example": "",
        "understanding": [],
        "ready": ready,
    }
    return FakeTurn.final({**output, **more})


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
    understood = [e for e in flow.store.read("events") if e.kind == UNDERSTOOD]
    assert understood[-1].data["question"] == "Which years should count?"  # what the turn asked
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
    assert (
        "Draft v2 of the protocol is ready for you to read. "
        "Its questions and criteria are the same as v1."
    ) in texts
    assert not any(t.startswith("Draft v1 ") for t in texts)


def test_a_revised_draft_says_what_changed(flow: ProjectFlow, tracker: CostTracker) -> None:
    # #224: compared with the version the person last saw
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    revised = _output(inclusion=["Evaluates an LLM", "Published 2019 or later"])
    revise_scoping(flow, FakeRuntime([FakeTurn.final(revised)], tracker), tracker, "2019+", HUMAN)
    said = [m.text for m in flow.store.read("chat") if m.text.startswith("Draft v2 ")]
    assert said == [
        "Draft v2 of the protocol is ready for you to read. What changed from v1:\n"
        "- Inclusion: added “Published 2019 or later”"
    ]


def test_a_draft_that_cannot_be_compared_says_why(flow: ProjectFlow, tracker: CostTracker) -> None:
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    flow.store.write_version("protocol", "not: [a protocol")  # a broken v2 on disk
    revise_scoping(
        flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker, "Again.", HUMAN
    )
    said = [m.text for m in flow.store.read("chat") if m.text.startswith("Draft v3 ")]
    assert len(said) == 1 and "It could not be compared with v2: " in said[0]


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
    assert reply.reply == "Noted.\n\nPress Draft the protocol when you are ready."  # not asked
    assert must_check_in(flow.store)  # and every turn after it, whatever the person says
    refused = scoping_interview(
        flow, FakeRuntime([_said("Question 16?")] * 9, tracker), tracker, "No."
    )
    assert not refused.ok and questions_asked(flow.store) == 15
    again, _ = _check_in(flow, tracker, "Hm.")
    assert again.reply == "Noted.\n\nPress Draft the protocol when you are ready."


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
    # two short messages: what it took from the answer, then the check-in
    assert [m.text for m in flow.store.read("chat")[-2:]] == ["Noted.", CHECK_IN_QUESTION]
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


def test_after_a_yes_the_interview_offers_the_draft_instead_of_asking_again(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # #260 R2-2: the person answered a check-in and the agent is still ready
    _ask(flow, tracker, 10)
    first, _ = _check_in(flow, tracker, "answer 10")
    assert first.reply == "Noted.\n\n" + CHECK_IN_QUESTION
    yes, _ = _check_in(flow, tracker, "Yes.")
    assert yes.reply == "Noted.\n\nPress Draft the protocol when you are ready."
    assert yes.ready and interview_ready(flow.store)
    assert [m.text for m in flow.store.read("chat")[-2:]] == ["Noted.", OFFER_TO_DRAFT]


def test_after_a_yes_to_an_early_check_in_the_interview_offers_the_draft(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _ask(flow, tracker, 2)  # well before the limit
    early, _ = _check_in(flow, tracker, "answer 2")
    assert early.reply == "Noted.\n\nDo I have enough to draft now?"  # its own words
    yes, _ = _check_in(flow, tracker, "Yes, go.")
    assert yes.reply == "Noted.\n\nPress Draft the protocol when you are ready."


@pytest.mark.parametrize(
    "confirm", ["Noted. Grey literature too?", "Noted (or all years?)", "Noted. \u5e74\u306f\uff1f"]
)
def test_after_a_yes_confirm_may_not_ask(
    flow: ProjectFlow, tracker: CostTracker, confirm: str
) -> None:
    # #421 R1-2: the offer replaces the question, so a question in confirm is corrected too
    _ask(flow, tracker, 2)
    _check_in(flow, tracker, "answer 2")
    sneaky = _turn(confirm, "x", ready=True)
    seen: list[str] = []
    turns = [sneaky, _said("Shall I draft?", ready=True)]

    def script(messages: list[Any]) -> FakeTurn:
        seen.extend(m.tool_result.error or "" for m in messages if m.tool_result is not None)
        return turns.pop(0)

    runtime = FakeRuntime(script, tracker)
    reply = scoping_interview(flow, runtime, tracker, "Yes.")
    assert reply.ok and reply.reply == "Noted.\n\nPress Draft the protocol when you are ready."
    # the correction says it in words (#424), not as the rule's regular expression
    (rejection,) = [text for text in seen if text]
    assert "is not allowed: confirm must not end in a question" in rejection
    assert "uff1f" not in rejection and "]*$" not in rejection
    # after a no, the agent's confirm and question are its own
    no, _ = _talk(flow, tracker, "No, not yet.", _said("Which years?"))
    assert no.ok and no.reply == "Noted. Is that right?" and no.pending == "Which years?"


def test_a_no_to_a_check_in_lets_the_agent_ask(flow: ProjectFlow, tracker: CostTracker) -> None:
    _ask(flow, tracker, 10)
    _check_in(flow, tracker, "answer 10")
    reply, _ = _talk(flow, tracker, "No, years matter.", _said("Which years?"))
    assert reply.reply == "Noted. Is that right?" and not reply.ready
    assert reply.pending == "Which years?"


def test_a_forced_check_in_refuses_a_question_in_confirm(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # #260 R2-1: on a forced turn only the question is fixed, so confirm may not carry one
    _ask(flow, tracker, 10)
    sneaky = _turn("Noted. Which databases?", "x", ready=True)
    runtime = FakeRuntime([sneaky, _said("Do I have enough?", ready=True)], tracker)
    reply = scoping_interview(flow, runtime, tracker, "answer 10")
    assert reply.ok and reply.reply == "Noted.\n\n" + CHECK_IN_QUESTION
    assert "Which databases" not in flow.store.read("chat")[-1].text  # corrected, not shown


def test_a_turn_reads_the_events_log_once(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #260 R2-3: the summary and the count come from one read
    _ask(flow, tracker, 2)
    reads: list[str] = []
    real = flow.store.read

    def counting(name: str, *args: Any, **kwargs: Any) -> Any:
        if sys._getframe(1).f_code.co_filename.endswith("interview.py"):  # its own reads only
            reads.append(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(flow.store, "read", counting)
    _talk(flow, tracker, "more", _said("Question 3?"))
    assert reads.count("events") == 1


def test_the_interview_opens_with_the_purpose_question(flow: ProjectFlow) -> None:
    assert open_interview(flow) == OPENING_MESSAGES
    chat = flow.store.read("chat")
    # short messages, one at a time: a greeting, the question, then the options
    assert [(m.role, m.stage, m.text) for m in chat] == [
        ("agent", "scoping", text) for text in OPENING_MESSAGES
    ]
    assert OPENING_QUESTION in OPENING_MESSAGES
    assert all(len(text.split()) <= 25 for text in OPENING_MESSAGES)
    events = flow.store.read("events")
    assert [e.kind for e in events].count(OPENED) == 1
    assert [e.by for e in events if e.kind == OPENED] == ["scoping-agent"]  # no person decided
    # it is the interview's first question, with nothing understood yet
    assert questions_asked(flow.store) == 1
    assert latest_understanding(flow.store) == ()
    assert not interview_ready(flow.store)
    assert flow.machine.status == "not_started"  # no stage moved
    # posted once: calling again changes nothing
    assert open_interview(flow) is None
    assert len(flow.store.read("chat")) == len(OPENING_MESSAGES)
    assert [e.kind for e in flow.store.read("events")].count(OPENED) == 1


def test_the_next_turn_sees_the_opening_question(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    reply, runtime = _talk(flow, tracker, "A section of a NIST report.", _said("Which question?"))
    messages = runtime.tasks[0].messages
    assert [(m.role, m.content) for m in messages[:3]] == [
        ("assistant", text) for text in OPENING_MESSAGES
    ]
    assert messages[3].content == "A section of a NIST report."
    assert "You have asked 1 of at most 10 questions." in runtime.tasks[0].system
    assert reply.questions_asked == 2


def test_no_opening_question_once_the_person_has_written(flow: ProjectFlow) -> None:
    flow.store.append("chat", ChatMessage(role="user", text="Hello", stage="scoping"))
    assert open_interview(flow) is None
    assert all(m.text != OPENING_QUESTION for m in flow.store.read("chat"))


def test_no_opening_question_after_an_interview_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _talk(flow, tracker, "Benchmarks for long context.", _said("Which years?"))
    chat_before = len(flow.store.read("chat"))
    assert open_interview(flow) is None
    assert len(flow.store.read("chat")) == chat_before


def test_no_opening_question_outside_a_fresh_scoping(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")
    assert open_interview(flow) is None  # still at the settings step
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    assert open_interview(flow) is None  # a draft is under way
    assert flow.store.read("chat") == []


# ---- H9-1d2: the agent restates, and holds its next question for the person's yes ----------------


def test_the_next_question_waits_for_the_persons_yes(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    reply, _ = _talk(flow, tracker, "A NIST report.", _said("Main question?", purpose="NIST"))
    assert reply.pending == "Main question?"
    assert pending_question(flow.store) == "Main question?"
    assert flow.store.read("chat")[-1].text == "Noted. Is that right?"
    assert reply.questions_asked == 2  # the opening and the held question
    # yes: the held question is posted, with no model call, once
    assert confirm_answer(flow, by=HUMAN) == "Main question?"
    # the person's yes shows in the chat as theirs, then the question
    assert [(m.role, m.text, m.stage) for m in flow.store.read("chat")[-2:]] == [
        ("user", CONFIRM_REPLY, "scoping"),
        ("agent", "Main question?", "scoping"),
    ]
    assert [e.by for e in flow.store.read("events") if e.kind == CONFIRMED] == [HUMAN]
    before = (len(flow.store.read("chat")), len(flow.store.read("events")))
    assert pending_question(flow.store) is None and confirm_answer(flow, by=HUMAN) is None
    assert (len(flow.store.read("chat")), len(flow.store.read("events"))) == before
    assert questions_asked(flow.store) == 2 and flow.machine.status == "not_started"


def test_a_restatement_that_already_asks_is_left_as_it_is(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    reply, _ = _talk(flow, tracker, "A report.", _turn("A NIST report, yes?", "Main question?"))
    assert reply.reply == "A NIST report, yes?" and reply.pending == "Main question?"


def test_only_a_person_confirms(flow: ProjectFlow, tracker: CostTracker) -> None:
    _talk(flow, tracker, "A NIST report.", _said("Main question?"))
    before = (len(flow.store.read("chat")), len(flow.store.read("events")))
    for by in ("scoping-agent", "agent", ""):
        with pytest.raises((DecisionError, ApprovalError)):
            confirm_answer(flow, by=by)
    assert (len(flow.store.read("chat")), len(flow.store.read("events"))) == before
    assert pending_question(flow.store) == "Main question?"


def test_nothing_is_confirmed_outside_the_interview(
    flow: ProjectFlow, tracker: CostTracker, tmp_path: Path
) -> None:
    assert confirm_answer(flow, by=HUMAN) is None  # nothing held yet
    early = ProjectFlow.create(tmp_path / "early", "early", "Early", "scoping")
    assert confirm_answer(early, by=HUMAN) is None  # still at the settings step
    _talk(flow, tracker, "A NIST report.", _said("Main question?"))
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    chat_before = len(flow.store.read("chat"))
    assert pending_question(flow.store) is None  # review of #673, R2-2: not reported as held
    assert confirm_answer(flow, by=HUMAN) is None  # a draft awaits review
    assert len(flow.store.read("chat")) == chat_before


def test_a_correction_typed_instead_of_yes_is_a_new_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A NIST report.", _said("Main question?"))
    _, runtime = _talk(flow, tracker, "No, a journal paper.", _said("Who reads it?"))
    # the agent sees its restatement and the correction, and is told how to handle one
    assert [m.content for m in runtime.tasks[0].messages][-3:] == [
        "A NIST report.",
        "Noted. Is that right?",
        "No, a journal paper.",
    ]
    assert "changes anything they said earlier" in runtime.tasks[0].system
    # the earlier held question is dropped, never posted: the new turn's own is held
    assert pending_question(flow.store) == "Who reads it?"
    assert confirm_answer(flow, by=HUMAN) == "Who reads it?"
    texts = [m.text for m in flow.store.read("chat")]
    assert "Main question?" not in texts and texts.count("Who reads it?") == 1


def test_a_held_question_is_dropped_once_the_person_writes(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _talk(flow, tracker, "A NIST report.", _said("Main question?"))
    flow.store.append("chat", ChatMessage(role="user", text="Wait.", stage="scoping"))
    assert pending_question(flow.store) is None and confirm_answer(flow, by=HUMAN) is None


def test_a_check_in_and_an_offer_to_draft_ask_at_once(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    reply, _ = _talk(flow, tracker, "That is all.", _said("Shall I draft?", ready=True))
    assert reply.pending is None and reply.reply == "Noted.\n\nShall I draft?"
    assert pending_question(flow.store) is None
    assert [m.text for m in flow.store.read("chat")[-2:]] == ["Noted.", "Shall I draft?"]
    offer, _ = _talk(flow, tracker, "Yes.", _said("Enough?", ready=True))
    assert offer.pending is None and offer.reply == "Noted.\n\n" + OFFER_TO_DRAFT
    assert pending_question(flow.store) is None


def test_a_reply_with_nothing_new_gets_the_question_at_once(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "Agents breaking rules.", _said("Main question?"))
    confirm_answer(flow, by=HUMAN)
    options = "Which is closest?\n1. Which methods detect it?\n2. When do agents switch?"
    reply, runtime = _talk(flow, tracker, "not really", _turn("", options))
    # no restatement of a no, nothing held: the question comes at once, as one message
    assert reply.ok and reply.pending is None and reply.reply == options
    assert pending_question(flow.store) is None
    last = flow.store.read("chat")[-1]
    assert (last.role, last.text) == ("agent", options)
    assert "never restate a no" in " ".join(runtime.tasks[0].system.split())


def test_a_check_in_may_have_nothing_to_restate(flow: ProjectFlow, tracker: CostTracker) -> None:
    # the rule that a check-in's confirm may not ask (#421) allows an empty one
    _ask(flow, tracker, 10)
    reply, runtime = _talk(flow, tracker, "ok", _turn("", "Enough?", ready=True))
    assert reply.ok and reply.reply == CHECK_IN_QUESTION and len(runtime.tasks) == 1


def test_a_question_asked_again_after_a_correction_is_not_counted(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?", purpose="Blog post"))
    confirm_answer(flow, by=HUMAN)
    _talk(flow, tracker, "How agents tip over.", _said("Which agents?"))
    confirm_answer(flow, by=HUMAN)
    assert questions_asked(flow.store) == 3
    reply, _ = _talk(
        flow,
        tracker,
        "Actually, my first answer: it is for a NIST report.",
        _said("Which  agents", purpose="NIST report"),  # the same, spacing and "?" aside
    )
    # nothing is hidden or rewound: the chat runs on, and the summary takes the correction
    assert [m.text for m in flow.store.read("chat")][-2:] == [
        "Actually, my first answer: it is for a NIST report.",
        "Noted. Is that right?",
    ]
    assert [(i.label, i.value) for i in latest_understanding(flow.store)] == [
        ("Purpose", "NIST report")
    ]
    assert reply.questions_asked == 3 and questions_asked(flow.store) == 3
    assert confirm_answer(flow, by=HUMAN) == "Which  agents"
    # a different question is a new one
    _talk(flow, tracker, "LLM agents.", _said("Which years?"))
    assert questions_asked(flow.store) == 4


def test_the_agent_is_shown_the_question_it_holds(flow: ProjectFlow, tracker: CostTracker) -> None:
    # review of #673, R1-2: a held question is in no chat message, so the prompt carries it
    open_interview(flow)
    _talk(flow, tracker, "A NIST report.", _said("Who will read the report?"))
    reply, runtime = _talk(flow, tracker, "yes", _turn("", "Who will read the report?"))
    system = runtime.tasks[0].system
    assert "# The question you are holding\n" in system
    assert "They have not\nseen it yet:\nWho will read the report?\n" in system
    assert "Who will read the report?" not in [m.content for m in runtime.tasks[0].messages]
    # a question to the agent is about what the person sees, not the held one (#687, R3-2)
    assert "never about this question" in " ".join(system.split())
    # asked now, at once, and not counted a second time
    assert reply.reply == "Who will read the report?" and reply.pending is None
    assert reply.questions_asked == 2 and questions_asked(flow.store) == 2
    # nothing is held any more, so the next turn is told of none
    _, later = _talk(flow, tracker, "Policy staff.", _said("Which years?"))
    assert "The question you are holding" not in later.tasks[0].system
    confirm_answer(flow, by=HUMAN)
    _, after_yes = _talk(flow, tracker, "Since 2020.", _said("Which agents?"))
    assert "The question you are holding" not in after_yes.tasks[0].system


def test_a_question_asked_again_is_not_taken_for_a_check_in(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #673, R1-1: repeat, then answer, then ready: the agent's own check-in is asked
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Which agents?"))
    confirm_answer(flow, by=HUMAN)
    repeat, _ = _talk(flow, tracker, "No: a NIST report.", _said("Which agents?"))
    assert (repeat.questions_asked, repeat.question_limit) == (2, 10)
    reply, runtime = _talk(flow, tracker, "LLM agents.", _said("Shall I draft it?", ready=True))
    assert reply.reply == "Noted.\n\nShall I draft it?"  # not the offer that follows a check-in
    assert runtime.tasks[0].output_rules == _ADVICE_RULES  # not the rules of the turn after one
    assert questions_asked(flow.store) == 2 and not must_check_in(flow.store)


def test_a_held_question_at_the_limit_gives_way_to_the_check_in(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # decisions/660.md: counted when its turn is recorded, so the 10th, if the person writes
    # instead of agreeing, is followed by the check-in and is not asked
    _ask(flow, tracker, 10)
    assert pending_question(flow.store) == "Question 9?" and must_check_in(flow.store)
    reply, runtime = _talk(flow, tracker, "yes", _said("Enough?", ready=True))
    assert reply.reply == "Noted.\n\n" + CHECK_IN_QUESTION
    assert "The question you are holding" not in runtime.tasks[0].system
    assert "Question 9?" not in [m.text for m in flow.store.read("chat")]


@pytest.mark.parametrize(
    "confirm", ["A NIST report (yes?)", "\u201cA NIST report?\u201d", "NIST\uff1f"]
)
def test_a_restatement_that_asks_inside_a_bracket_or_quote_is_left_as_it_is(
    flow: ProjectFlow, tracker: CostTracker, confirm: str
) -> None:
    reply, _ = _talk(flow, tracker, "A report.", _turn(confirm, "Main question?"))
    assert reply.reply == confirm and reply.pending == "Main question?"


def test_a_full_width_question_mark_does_not_make_a_question_new(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _talk(flow, tracker, "A report.", _said("Main question?"))
    _talk(flow, tracker, "No, a paper.", _said("Main question\uff1f"))
    assert questions_asked(flow.store) == 1


def test_a_failed_turn_leaves_the_question_held_for_the_next(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #673, R2-1: hold, a turn that fails, a retry: the agent is still told the question
    _talk(flow, tracker, "A NIST report.", _said("Who will read the report?"))
    failed, _ = _talk(flow, tracker, "yes", FakeTurn.final({"reply": ""}))
    assert not failed.ok
    assert pending_question(flow.store) is None  # the person wrote: there is no yes to press
    reply, runtime = _talk(flow, tracker, "yes", _turn("", "Who will read the report?"))
    assert "They have not\nseen it yet:\nWho will read the report?\n" in runtime.tasks[0].system
    assert reply.reply == "Who will read the report?" and reply.questions_asked == 1


# ---- H9-1d3: the person's own words, why and example, a recommendation when asked ----------------


def test_each_summary_line_quotes_the_persons_own_words(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "It is for a NIST report,  read by policy staff.", _said("Main question?"))
    confirm_answer(flow, by=HUMAN)
    understood = [
        # found, though the agent changed the case and the spacing: kept as the person wrote it
        {"label": "Purpose", "value": "NIST report", "quote": '"it is for a NIST report, read"'},
        # the agent's own wording: dropped, the line stays
        {"label": "Audience", "value": "Policy staff", "quote": "policy makers at NIST"},
        # the person's yes is not an answer
        {"label": "Agreed", "value": "Yes", "quote": "Yes, that's right."},
    ]
    _talk(
        flow, tracker, "How agents tip over.", _turn("Noted.", "Years?", understanding=understood)
    )
    quotes = {i.label: i.quote for i in latest_understanding(flow.store)}
    assert quotes == {"Purpose": "It is for a NIST report, read", "Audience": "", "Agreed": ""}
    # the next turn's agent, the drafting agent and Explore read the quote with the line
    line = '- Purpose: NIST report (the person said: "It is for a NIST report, read")'
    text = conversation_text(flow.store)  # what the drafting agent and Explore are given
    assert text is not None and line in text
    _, runtime = _talk(flow, tracker, "Since 2020.", _said("Which agents?"))
    assert line in runtime.tasks[0].system
    assert "- Audience: Policy staff\n" in runtime.tasks[0].system  # no quote, no bracket


def test_a_quote_too_short_to_place_is_dropped(flow: ProjectFlow, tracker: CostTracker) -> None:
    understood = [{"label": "Years", "value": "2020 on", "quote": "20"}]
    _talk(flow, tracker, "Since 2020.", _turn("Noted.", "Which?", understanding=understood))
    assert [i.quote for i in latest_understanding(flow.store)] == [""]


def test_an_over_long_quote_is_sent_back(flow: ProjectFlow, tracker: CostTracker) -> None:
    long = [{"label": "Years", "value": "2020 on", "quote": "x" * (MAX_QUOTE + 1)}]
    runtime = FakeRuntime(
        [_turn("Noted.", "Which?", understanding=long), _said("Which?", years="2020 on")], tracker
    )
    reply = scoping_interview(flow, runtime, tracker, "Since 2020.")
    assert reply.ok and [i.quote for i in reply.understanding] == [""]  # the corrected output


@pytest.mark.parametrize(
    ("said", "quote", "kept"),
    [
        # review of #687, R1-3: the words that matched, though an earlier character folds longer
        ("Stra\u00dfe studies, then NIST reports.", "nist reports", "NIST reports"),
        ("We start with agents.", "art", ""),  # inside a word: not their words
        ("It\u2019s for the committee.", "It's for the committee", "It\u2019s for the committee"),
        ("Call it \u201crule breaking\u201d.", '"rule breaking"', "rule breaking"),
    ],
)
def test_a_quote_is_matched_as_whole_words_in_the_persons_own_characters(
    flow: ProjectFlow, tracker: CostTracker, said: str, quote: str, kept: str
) -> None:
    understood = [{"label": "Point", "value": "x", "quote": quote}]
    _talk(flow, tracker, said, _turn("Noted.", "Which?", understanding=understood))
    assert [i.quote for i in latest_understanding(flow.store)] == [kept]


def test_the_restatement_carries_the_persons_words(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    turn = _turn(
        "You want a field map.", "Main question?", confirm_quote="check what has been done"
    )
    _talk(flow, tracker, "I want to check what has been done in this field.", turn)
    said = flow.store.read("chat")[-1]
    assert said.text == "You want a field map. Is that right?"
    assert said.quote == "check what has been done"
    # a quote not in the person's words is left off
    turn = _turn("A NIST report.", "Main question?", confirm_quote="for NIST policy staff")
    _talk(flow, tracker, "No, a report.", turn)
    assert flow.store.read("chat")[-1].quote is None


def test_a_quote_of_the_whole_last_message_is_left_off(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    turn = _turn("A NIST report.", "Main question?", confirm_quote="for a NIST report")
    _talk(flow, tracker, "For a NIST report.", turn)
    assert flow.store.read("chat")[-1].quote is None


def test_each_question_says_why_and_gives_an_example(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    turn = _turn(
        "A dissertation chapter.",
        "What should the review answer?\n- the main question\n- up to three more",
        why="Why I ask: The questions decide what every paper is read for.",
        example="For example: How do agents switch from following rules to breaking them?",
    )
    _talk(flow, tracker, "A dissertation chapter.", turn)
    restated = flow.store.read("chat")[-1]
    assert restated.why is None and restated.example is None  # the restatement is not a question
    # the held question keeps its explanation when the person says yes, its lead-ins dropped
    confirm_answer(flow, by=HUMAN)
    asked = flow.store.read("chat")[-1]
    assert asked.text.startswith("What should the review answer?")
    assert asked.why == "The questions decide what every paper is read for."
    assert asked.example == "How do agents switch from following rules to breaking them?"


def test_a_question_asked_at_once_carries_its_explanation(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _talk(flow, tracker, "not sure", _turn("", "Which years?", why="Years bound the search."))
    asked = flow.store.read("chat")[-1]
    assert (asked.text, asked.why, asked.example) == (
        "Which years?",
        "Years bound the search.",
        None,
    )


def test_a_check_in_carries_no_explanation(flow: ProjectFlow, tracker: CostTracker) -> None:
    turn = _turn("Noted.", "Shall I draft?", ready=True, why="Because.", example="Yes.")
    _talk(flow, tracker, "That is all.", turn)
    assert [(m.why, m.example, m.quote) for m in flow.store.read("chat")[-2:]] == [
        (None, None, None),
        (None, None, None),
    ]


def test_the_method_plans_six_rounds_and_asks_for_anything_else(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    method = method_for("scoping", "interview")
    for round_ in ("1. Purpose", "2. Questions", "3. Scope", "4. Boundaries", "5. Extraction"):
        assert round_ in method
    assert "6. Anything else" in method and "Explain each new round" in method
    assert CHECK_IN_QUESTION.endswith("or is there anything else worth adding?")
    _, runtime = _talk(flow, tracker, "Benchmarks.", _said("What is it for?"))
    words = " ".join(runtime.tasks[0].system.split())
    assert "numbered line" in words and "copied exactly" in words


def test_a_held_question_asked_by_the_model_keeps_its_explanation(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #687, R1-4: the person typed their yes, so the model asks the held question
    held = _turn("A NIST report.", "Main question?", why="It sets the scope.", example="How X?")
    _talk(flow, tracker, "A NIST report.", held)
    _talk(flow, tracker, "yes", _turn("", "Main question?"))  # the model gives no why or example
    asked = flow.store.read("chat")[-1]
    assert (asked.text, asked.why, asked.example) == (
        "Main question?",
        "It sets the scope.",
        "How X?",
    )
    # a different question gets only what the model gave
    _talk(flow, tracker, "A NIST report.", held)
    _talk(flow, tracker, "yes, and since 2020", _turn("", "Which agents?"))
    other = flow.store.read("chat")[-1]
    assert (other.text, other.why, other.example) == ("Which agents?", None, None)


def test_an_answer_that_uses_the_words_is_restated_as_an_answer(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # the code reads no wording: whether the person asked for a view is the agent's own reading
    open_interview(flow)
    for said in (
        "It will feed NIST's recommendations to agencies.",
        "Yes, go with your recommendation.",
        "No, your suggestion is too narrow: include 2015 to 2020.",
        "The method, the results and any recommendations.",
    ):
        reply, runtime = _talk(flow, tracker, said, _said("Main question?"))
        assert reply.ok and reply.reply == "Noted. Is that right?"  # an ordinary restatement
        assert len(runtime.tasks) == 1 and runtime.tasks[0].output_rules == _ADVICE_RULES
    words = " ".join(runtime.tasks[0].system.split())
    assert '"asked_for_view" says which kind of message their last one was' in words
    assert "yes, go with your recommendation" in words and "any recommendations" in words
    # the agent's choice is not the person's until they agree (review of #687, R3-1)
    assert 'add it to "understanding" only once they have said yes' in words


def test_asked_for_its_view_the_agent_must_give_one(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # H9-1d3b (#697): a turn the agent marks as asked for its view needs a recommendation
    open_interview(flow)
    _talk(flow, tracker, "Rule-breaking agents.", _said("Which years and languages?"))
    confirm_answer(flow, by=HUMAN)
    nothing = _turn("", "Which kinds of agents?", asked_for_view=True)
    options = _turn("1. Since 2018.\n2. Since 2020.", "Which kinds of agents?", asked_for_view=True)
    pick = _turn(
        "I'd use 2020 onward, English only: that is when LLM agents appear.",
        "Which kinds of agents?",
        asked_for_view=True,
    )
    # an empty reply, then a list of options, are each sent back; the recommendation is posted
    runtime = FakeRuntime([nothing, options, pick], tracker)
    reply = scoping_interview(flow, runtime, tracker, "Anything you recommend?")
    assert reply.ok and len(runtime.tasks) == 1
    assert flow.store.read("chat")[-1].text == (
        "I'd use 2020 onward, English only: that is when LLM agents appear. Shall we go with that?"
    )
    assert reply.pending == "Which kinds of agents?"
    assert pending_question(flow.store) == "Which kinds of agents?"


@pytest.mark.parametrize(
    "dodge",
    [
        "- Since 2018.\n- Since 2020.",  # a bulleted list
        "(1) Since 2018. (2) Since 2020.\n(2) Since 2020.",  # a bracketed one
        "Either:\n2) since 2020",
        " " * 30,  # nothing but spaces
        "2020",  # a single word is no recommendation with its reason
    ],
)
def test_a_list_or_an_empty_reply_is_no_recommendation(
    flow: ProjectFlow, tracker: CostTracker, dodge: str
) -> None:
    # review of #734, R1-1 and R1-3: sent back, and told why
    pick = _turn("Use 2020 onward.", "Which kinds of agents?", asked_for_view=True)  # short is fine
    dodged = _turn(dodge, "x", asked_for_view=True)
    runtime = FakeRuntime([dodged, pick], tracker)
    reply = scoping_interview(flow, runtime, tracker, "Anything you recommend?")
    assert reply.ok and reply.reply == "Use 2020 onward. Shall we go with that?"
    # the correction the agent was given says what is missing, not only which rule failed
    problem = submission_problem(dodged.output, runtime.tasks[0])
    assert problem is not None and "the person asked for your recommendation" in problem


def test_a_recommendation_that_already_asks_is_left_as_it_is(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    pick = _turn(
        "I'd take 2020 onward, for the reason above. Agreed?", "Which?", asked_for_view=True
    )
    reply, _ = _talk(flow, tracker, "up to you", pick)
    assert reply.reply == "I'd take 2020 onward, for the reason above. Agreed?"


def test_a_turn_that_never_gives_its_recommendation_fails(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    empty = _turn("", "Which kinds of agents?", asked_for_view=True)
    runtime = FakeRuntime([empty] * 9, tracker)
    reply = scoping_interview(flow, runtime, tracker, "What would you pick?")
    assert not reply.ok and reply.stop_reason == "invalid_output"
    assert flow.store.read("chat")[-1].role == "system"  # the reason, in the chat


def test_a_recommendation_asked_for_after_a_check_in_keeps_the_interview_open(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # the turn after a check-in has its own rule (no question in confirm while still ready);
    # both rules hold together
    _ask(flow, tracker, 2)
    _check_in(flow, tracker, "answer 2")
    add = _turn(
        "I would add the years to cover: they bound the search.",
        "Which years?",
        asked_for_view=True,
    )
    reply, runtime = _talk(flow, tracker, "anything you would add?", add)
    assert runtime.tasks[0].output_rules == {"allOf": [_AFTER_CHECK_IN_RULES, _ADVICE_RULES]}
    assert reply.ok and not reply.ready and reply.pending == "Which years?"
    assert reply.reply.endswith("Shall we go with that?")
    # still ready, a recommendation is given with no question, and the offer to draft follows
    _check_in(flow, tracker, "ok")
    stay = _turn("I would add nothing more: this is enough.", "x", ready=True, asked_for_view=True)
    done, _ = _talk(flow, tracker, "anything else you suggest?", stay)
    assert done.reply == "I would add nothing more: this is enough.\n\n" + OFFER_TO_DRAFT


def test_a_recommendation_at_a_forced_check_in_ends_without_a_question(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #734, R1-2: the prompt and the count text say so, and a question there is corrected
    _ask(flow, tracker, 10)
    asks = _turn(
        "I would settle the years first. Shall we go with that?", "x", True, asked_for_view=True
    )
    states = _turn("I would settle the years first.", "x", True, asked_for_view=True)
    runtime = FakeRuntime([asks, states], tracker)
    reply = scoping_interview(flow, runtime, tracker, "up to you")
    assert reply.ok and reply.reply == "I would settle the years first.\n\n" + CHECK_IN_QUESTION
    system = " ".join(runtime.tasks[0].system.split())
    assert "is given there as a statement" in system
    assert "give it as a statement with no closing question" in system


def test_a_forced_check_in_still_checks_in_when_asked_for_a_view(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _ask(flow, tracker, 10)
    pick = _turn(
        "I would settle the years first, as they bound it.", "x", ready=True, asked_for_view=True
    )
    reply, runtime = _talk(flow, tracker, "up to you", pick)
    assert runtime.tasks[0].output_rules == {"allOf": [_CHECK_IN_RULES, _ADVICE_RULES]}
    assert (
        reply.reply == "I would settle the years first, as they bound it.\n\n" + CHECK_IN_QUESTION
    )


# ---- H9-1d4: the person edits a summary line or an earlier answer --------------------------------


def _sizes(flow: ProjectFlow) -> tuple[int, int]:
    return len(flow.store.read("chat")), len(flow.store.read("events"))


def test_the_person_edits_a_summary_line_and_the_agent_keeps_it(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?", purpose="Blog post", years="2020"))
    items = edit_understanding(flow, "Purpose", "A NIST  report section", by=HUMAN)
    assert [(i.label, i.value, i.edited) for i in items] == [
        ("Purpose", "A NIST report section", True),
        ("Years", "2020", False),
    ]
    assert latest_understanding(flow.store) == items
    (edit,) = [e for e in flow.store.read("events") if e.kind == SUMMARY_EDITED]
    assert (edit.by, edit.data["label"]) == (HUMAN, "Purpose")
    assert (edit.data["previous"], edit.data["value"]) == ("Blog post", "A NIST report section")
    # an edit does not move the interview: the count, ready and the held question are as they were
    assert pending_question(flow.store) == "Main question?"
    assert questions_asked(flow.store) == 2 and not interview_ready(flow.store)
    # the agent is told the line is the person's, and it stays marked while the agent keeps it
    _, runtime = _talk(
        flow, tracker, "Yes.", _said("Which agents?", purpose="A NIST report section", years="2020")
    )
    assert "- Purpose: A NIST report section (written by the person" in runtime.tasks[0].system
    assert "- Years: 2020\n" in runtime.tasks[0].system
    assert "marked as written by the person" in " ".join(runtime.tasks[0].system.split())
    assert [i.edited for i in latest_understanding(flow.store)] == [True, False]
    # once the agent changes the line (the person said so in the chat), it is the agent's again
    _talk(flow, tracker, "Make it a chapter.", _said("Which agents?", purpose="A chapter"))
    assert [(i.value, i.edited) for i in latest_understanding(flow.store)] == [("A chapter", False)]


def test_a_summary_edit_adds_and_removes_lines(flow: ProjectFlow, tracker: CostTracker) -> None:
    items = edit_understanding(flow, "Audience", "Policy staff", by=HUMAN)  # before any turn
    assert [(i.label, i.value, i.edited) for i in items] == [("Audience", "Policy staff", True)]
    edit_understanding(flow, "Years", "2020 on", by=HUMAN)
    items = edit_understanding(flow, "Audience", "", by=HUMAN)
    assert [i.label for i in items] == ["Years"] and latest_understanding(flow.store) == items
    removed = [e for e in flow.store.read("events") if e.kind == SUMMARY_EDITED][-1]
    assert (removed.data["previous"], removed.data["value"]) == ("Policy staff", None)
    # the drafting agent reads the person's lines too
    text = conversation_text(flow.store)
    assert text is not None and "- Years: 2020 on (written by the person" in text


def test_a_summary_edit_is_refused_with_nothing_written(
    flow: ProjectFlow, tracker: CostTracker, tmp_path: Path
) -> None:
    before = _sizes(flow)
    with pytest.raises((DecisionError, ApprovalError)):
        edit_understanding(flow, "Years", "2021", by="scoping-agent")
    with pytest.raises(ValueError, match="which line"):
        edit_understanding(flow, "  ", "2021", by=HUMAN)
    with pytest.raises(ValueError, match="no line"):
        edit_understanding(flow, "Years", "", by=HUMAN)
    assert _sizes(flow) == before
    early = ProjectFlow.create(tmp_path / "early", "early", "Early", "scoping")
    with pytest.raises(TransitionError):
        edit_understanding(early, "Years", "2021", by=HUMAN)  # still at the settings step
    run_scoping(flow, FakeRuntime([FakeTurn.final(_output())], tracker), tracker)
    before = _sizes(flow)
    with pytest.raises(TransitionError, match="only during the scoping interview"):
        edit_understanding(flow, "Years", "2021", by=HUMAN)  # a draft awaits review
    assert _sizes(flow) == before


def test_changing_an_earlier_answer_keeps_the_conversation_going(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?", purpose="Blog post"))
    confirm_answer(flow, by=HUMAN)
    _talk(flow, tracker, "How agents tip over.", _said("Which agents?"))
    confirm_answer(flow, by=HUMAN)
    first = next(m for m in flow.store.read("chat") if m.text == "A blog post.")
    before = len(flow.store.read("chat"))

    runtime = FakeRuntime([_said("Which agents?", purpose="NIST report")], tracker)
    reply = scoping_interview(flow, runtime, tracker, "A NIST report.", edit=first.time, by=HUMAN)
    assert reply.ok
    # the agent is told what changed, after the whole conversation
    told = runtime.tasks[0].messages[-1].content
    assert "A blog post." in told and "A NIST report." in told
    assert "How agents tip over." in [m.content for m in runtime.tasks[0].messages]
    # nothing is cut: a note and the agent's reply follow at the end
    shown = chat_view(flow.store)
    assert len(shown) == before + 2
    assert shown[before].text == (
        f"{EDIT_NOTE}\u201cA blog post.\u201d to: \u201cA NIST report.\u201d"
    )
    assert shown[before].text == told  # the chat and the agent are given the same note
    # the answer shows its new wording, marked as edited; the log keeps the old
    changed = next(m for m in shown if m.time == first.time)
    assert (changed.text, changed.edited_from) == ("A NIST report.", "A blog post.")
    assert [m.edited_from for m in shown if m.time != first.time] == [None] * (len(shown) - 1)
    assert "A blog post." in [m.text for m in flow.store.read("chat")]
    (event,) = [e for e in flow.store.read("events") if e.kind == ANSWER_EDITED]
    assert (event.by, event.data["previous"], event.data["text"]) == (
        HUMAN,
        "A blog post.",
        "A NIST report.",
    )
    # the question asked again is not a new one
    assert reply.questions_asked == 3 and questions_asked(flow.store) == 3
    # it can be changed again, from its new wording
    runtime = FakeRuntime([_said("Which agents?")], tracker)
    scoping_interview(flow, runtime, tracker, "A NIST report chapter.", edit=first.time, by=HUMAN)
    assert "\u201cA NIST report.\u201d" in runtime.tasks[0].messages[-1].content
    again = next(m for m in chat_view(flow.store) if m.time == first.time)
    assert (again.text, again.edited_from) == ("A NIST report chapter.", "A blog post.")


def test_a_quote_is_found_in_an_answer_as_it_now_reads(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    first = next(m for m in flow.store.read("chat") if m.text == "A blog post.")
    understood = [
        {"label": "Purpose", "value": "NIST report", "quote": "a NIST report"},
        {"label": "Was", "value": "Blog", "quote": "a blog post"},  # no longer what they say
    ]
    runtime = FakeRuntime([_turn("Noted.", "Main question?", understanding=understood)], tracker)
    scoping_interview(flow, runtime, tracker, "A NIST report.", edit=first.time, by=HUMAN)
    assert [i.quote for i in latest_understanding(flow.store)] == ["A NIST report", ""]


def test_only_the_persons_answers_can_be_changed(flow: ProjectFlow, tracker: CostTracker) -> None:
    open_interview(flow)
    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    confirm_answer(flow, by=HUMAN)
    chat = flow.store.read("chat")
    agent = next(m for m in chat if m.role == "agent")
    yes = next(m for m in chat if m.text == CONFIRM_REPLY)
    mine = next(m for m in chat if m.text == "A blog post.")
    before = _sizes(flow)
    runtime = FakeRuntime([], tracker)
    for when in (agent.time, yes.time, mine.time.replace(year=2001)):
        with pytest.raises(EditError):
            scoping_interview(flow, runtime, tracker, "x", edit=when, by=HUMAN)
    for by in (None, "scoping-agent"):  # an edit names the person who made it
        with pytest.raises((DecisionError, ApprovalError)):
            scoping_interview(flow, runtime, tracker, "x", edit=mine.time, by=by)
    assert _sizes(flow) == before and runtime.tasks == []
    # a note about an edit is not an answer to change either
    scoping_interview(
        flow,
        FakeRuntime([_said("Main question?")], tracker),
        tracker,
        "y",
        edit=mine.time,
        by=HUMAN,
    )
    note = next(m for m in flow.store.read("chat") if m.text.startswith(EDIT_NOTE))
    with pytest.raises(EditError):
        scoping_interview(flow, runtime, tracker, "z", edit=note.time, by=HUMAN)


def test_a_removed_summary_line_is_named_to_every_later_reader(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #710, R1-1: without this the agent, told to keep the full summary, adds it back
    _talk(flow, tracker, "Since 2020, in English.", _said("Which?", years="2020", language="En"))
    edit_understanding(flow, "Years", "", by=HUMAN)
    note = "- Years\nRemoved by the person: leave these out unless they bring them up again."
    # the next turn's agent is told, and so are the drafting agent and Explore
    _, runtime = _talk(flow, tracker, "LLM agents.", _said("Which designs?", language="En"))
    assert "# Lines the person removed from your summary\n" + note in runtime.tasks[0].system
    text = conversation_text(flow.store)
    assert text is not None and "Lines the person removed from that summary:\n" + note in text
    # still so after that turn (it left the line out), and on the turn after it
    _, later = _talk(flow, tracker, "Experiments.", _said("Which venues?", language="En"))
    assert note in later.tasks[0].system
    assert [i.label for i in latest_understanding(flow.store)] == ["Language"]
    # the person puts it back, in the chat or on the page: it is no longer a removed line
    _talk(flow, tracker, "Use 2018 on.", _said("Which venues?", language="En", years="2018 on"))
    _, after = _talk(flow, tracker, "Any.", _said("Which?", language="En", years="2018 on"))
    assert "Lines the person removed" not in after.tasks[0].system
    edit_understanding(flow, "Language", "", by=HUMAN)
    edit_understanding(flow, "Language", "English", by=HUMAN)
    text = conversation_text(flow.store)
    assert text is not None and "Lines the person removed" not in text


def test_an_edit_sent_with_another_offset_is_still_shown(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #710, R1-2: the same instant written with +02:00 names the same answer
    from datetime import timedelta, timezone

    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    first = next(m for m in flow.store.read("chat") if m.text == "A blog post.")
    elsewhere = first.time.astimezone(timezone(timedelta(hours=2)))
    assert elsewhere == first.time and elsewhere.isoformat() != first.time.isoformat()
    runtime = FakeRuntime([_said("Main question?")], tracker)
    scoping_interview(flow, runtime, tracker, "A NIST report.", edit=elsewhere, by=HUMAN)
    changed = next(m for m in chat_view(flow.store) if m.time == first.time)
    assert (changed.text, changed.edited_from) == ("A NIST report.", "A blog post.")
    (event,) = [e for e in flow.store.read("events") if e.kind == ANSWER_EDITED]
    assert event.data["time"] == first.time.isoformat()


def test_superseded_wording_is_not_quoted_after_a_second_edit(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #710, R1-3: the notes about edits hold old wordings; they are not answers
    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    first = next(m for m in flow.store.read("chat") if m.text == "A blog post.")
    runtime = FakeRuntime([_said("Main question?")], tracker)
    scoping_interview(flow, runtime, tracker, "A NIST report.", edit=first.time, by=HUMAN)
    understood = [
        {"label": "Now", "value": "Chapter", "quote": "a dissertation chapter"},
        {"label": "Before", "value": "Report", "quote": "A NIST report"},
        {"label": "First", "value": "Blog", "quote": "a blog post"},
        {"label": "Note", "value": "x", "quote": "I changed my earlier answer"},
    ]
    runtime = FakeRuntime([_turn("Noted.", "Main question?", understanding=understood)], tracker)
    scoping_interview(flow, runtime, tracker, "A dissertation chapter.", edit=first.time, by=HUMAN)
    quotes = [i.quote for i in latest_understanding(flow.store)]
    assert quotes == ["A dissertation chapter", "", "", ""]


def test_later_readers_can_tell_which_answer_changed(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #710, R1-4: the note in the log gives the old wording and the new
    _talk(flow, tracker, "A blog post.", _said("Main question?"))
    first = next(m for m in flow.store.read("chat") if m.text == "A blog post.")
    failed = FakeRuntime([FakeTurn.final({"reply": ""})], tracker)  # the edit's own turn fails
    assert not scoping_interview(
        flow, failed, tracker, "A NIST report.", edit=first.time, by=HUMAN
    ).ok
    note = "I changed my earlier answer \u201cA blog post.\u201d to: \u201cA NIST report.\u201d"
    _, runtime = _talk(flow, tracker, "Go on.", _said("Main question?"))
    assert note in [m.content for m in runtime.tasks[0].messages]
    text = conversation_text(flow.store)
    assert text is not None and f"Person: {note}" in text


def test_a_summary_line_is_found_whatever_its_labels_spacing(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    # review of #710, R1-5: the agent wrote "Main  question"; the person's label is collapsed
    spaced = [{"label": "Main  question", "value": "How?", "quote": ""}]
    _talk(flow, tracker, "How agents tip.", _turn("Noted.", "Which?", understanding=spaced))
    items = edit_understanding(flow, "Main question", "How do agents tip over?", by=HUMAN)
    assert [(i.label, i.value, i.edited) for i in items] == [
        ("Main  question", "How do agents tip over?", True)
    ]
    assert edit_understanding(flow, " Main   question ", "", by=HUMAN) == ()


def test_the_summary_takes_no_more_lines_than_the_agent_may_return(flow: ProjectFlow) -> None:
    # review of #710, R1-6
    for n in range(12):
        edit_understanding(flow, f"Line {n}", "x", by=HUMAN)
    before = _sizes(flow)
    with pytest.raises(ValueError, match="at most 12 lines"):
        edit_understanding(flow, "Line 12", "x", by=HUMAN)
    assert _sizes(flow) == before
    assert len(edit_understanding(flow, "Line 3", "changed", by=HUMAN)) == 12  # a change is fine
