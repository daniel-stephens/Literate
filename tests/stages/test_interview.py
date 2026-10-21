"""Scoping as a conversation (H1-8a): the interview, drafting from it, and revising by talking."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.attachments import add_attachment
from literate.core.flow import ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.interview import (
    UNDERSTOOD,
    conversation_text,
    interview_ready,
    latest_understanding,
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


def _said(reply: str, ready: bool = False, **understood: str) -> FakeTurn:
    items = [{"label": k.replace("_", " ").capitalize(), "value": v} for k, v in understood.items()]
    return FakeTurn.final({"reply": reply, "understanding": items, "ready": ready})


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
    assert reply.ok and reply.reply == "Which years should count?" and not reply.ready
    assert [(i.label, i.value) for i in reply.understanding] == [
        ("Purpose", "Position a new benchmark")
    ]
    chat = flow.store.read("chat")
    assert [(m.role, m.text, m.stage) for m in chat] == [
        ("user", "I want to position a benchmark against prior work.", "scoping"),
        ("agent", "Which years should count?", "scoping"),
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
        "Years?",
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
    assert "Person: Benchmarks for multi-party QA.\nYou: Years?" in first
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
