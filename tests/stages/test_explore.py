"""Scoping, explore first (H1-6): directions with their search queries (no pilot search since
#974), and suggestions on a draft."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.attachments import add_attachment
from literate.core.directions import directions_from_yaml
from literate.core.flow import ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.models import ChatMessage, Event
from literate.core.protocol import ProtocolError, protocol_from_yaml
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.explore import EXPLORED, explore_scoping
from literate.stages.interview import UNDERSTOOD
from literate.stages.scoping import accept_suggestion, run_scoping
from tests.stages.test_scoping import HUMAN
from tests.stages.test_scoping import _output as scoping_output


def _directions(n: int = 3, query: str = '"long context" AND angle{i}') -> dict[str, Any]:
    return {
        "directions": [
            {
                "title": f"Angle {i}",
                "review_question": f"How is angle {i} studied?",
                "finds": f"What angle {i} finds.",
                "helps": "Researchers choosing a benchmark.",
                "scope": ["narrow", "medium", "broad"][i % 3],
                "query": query.format(i=i),
            }
            for i in range(1, n + 1)
        ]
    }


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def test_directions_with_their_queries(flow: ProjectFlow, tracker: CostTracker) -> None:
    runtime = FakeRuntime([FakeTurn.final(_directions(query="long context angle{i}"))], tracker)
    outcome = explore_scoping(flow, runtime, tracker, request="something on LLMs")
    assert outcome.ok and outcome.directions_version == 1
    saved = directions_from_yaml(flow.store.read_latest("directions")[1])  # type: ignore[index]
    assert saved.request == "something on LLMs"
    assert [d.id for d in saved.directions] == ["D1", "D2", "D3"]
    # #974: the suggested query stays; no pilot search is run
    assert saved.directions[0].query == "long context angle1"
    assert all(d.pilot is None for d in saved.directions)
    # advice only: the stage did not move; the person's words and a summary are in the chat
    assert flow.machine.status == "not_started"
    chat = flow.store.read("chat")
    assert chat[0].role == "user" and chat[0].text == "something on LLMs"
    assert "D1 Angle 1" in chat[-1].text
    assert [e.data for e in flow.store.read("events") if e.kind == EXPLORED] == [{"version": 1}]
    assert "something on LLMs" in runtime.tasks[0].messages[0].content


def test_the_query_is_for_any_database_and_never_run(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    runtime = FakeRuntime([FakeTurn.final(_directions())], tracker)
    assert explore_scoping(flow, runtime, tracker).ok
    (task,) = runtime.tasks
    assert "start searching a bibliographic" in task.system
    assert "AND and OR are allowed." in task.system and task.output_rules is None
    assert "run once" not in task.system


def test_a_config_stored_with_databases_does_not_stop_explore(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    flow.store.write_config_text("databases: [openalex, jstor]\n")  # from before #974
    runtime = FakeRuntime([FakeTurn.final(_directions(2))], tracker)
    assert explore_scoping(flow, runtime, tracker).ok


@pytest.mark.parametrize(
    "output",
    [
        {"directions": _directions(1)["directions"]},  # fewer than two
        {"directions": [{**_directions(2)["directions"][0], "scope": "huge"}] * 2},
    ],
)
def test_invalid_output_writes_nothing(
    flow: ProjectFlow, tracker: CostTracker, output: dict[str, Any]
) -> None:
    runtime = FakeRuntime([FakeTurn.final(output)] * 3, tracker)
    outcome = explore_scoping(flow, runtime, tracker)
    assert not outcome.ok
    assert flow.store.read_latest("directions") is None
    assert flow.machine.status == "not_started"
    assert any("failed" in e.data for e in flow.store.read("events") if e.kind == EXPLORED)


def test_only_at_scoping(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")  # still at project
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="explored at scoping"):
        explore_scoping(flow, FakeRuntime([], tracker), tracker)


# ---- suggestions -----------------------------------------------------------------------------


def _draft_with_suggestions(flow: ProjectFlow, tracker: CostTracker) -> None:
    suggestions = {
        "questions": [
            {"text": "Is compute cost reported?", "answer_type": "yes_no"},
            {"text": "Which modality?", "answer_type": "category", "categories": ["text", "image"]},
        ],
        "inclusion": ["Published in a peer-reviewed venue"],
        "exclusion": ["Only a model card"],
    }
    runtime = FakeRuntime([FakeTurn.final(scoping_output(suggestions=suggestions))], tracker)
    assert run_scoping(flow, runtime, tracker).ok


def test_a_draft_keeps_its_suggestions_apart(flow: ProjectFlow, tracker: CostTracker) -> None:
    _draft_with_suggestions(flow, tracker)
    protocol = protocol_from_yaml(flow.store.read_latest("protocol")[1])  # type: ignore[index]
    assert [q.id for q in protocol.questions] == ["Q1", "Q2"]
    assert [(s.id, s.kind) for s in protocol.suggestions] == [
        ("S1", "question"),
        ("S2", "question"),
        ("S3", "inclusion"),
        ("S4", "exclusion"),
    ]


def test_accepting_suggestions(flow: ProjectFlow, tracker: CostTracker) -> None:
    _draft_with_suggestions(flow, tracker)
    assert accept_suggestion(flow, "S2", by=HUMAN) == 2
    assert accept_suggestion(flow, "S4", by=HUMAN) == 3
    protocol = protocol_from_yaml(flow.store.read_latest("protocol")[1])  # type: ignore[index]
    added = protocol.questions[-1]
    assert (added.id, added.answer_type, added.categories, added.source) == (
        "Q3",
        "category",
        ("text", "image"),
        "user",
    )
    assert [c.id for c in protocol.exclusion] == ["E1", "E2"]
    assert protocol.exclusion[-1].text == "Only a model card"
    assert [s.id for s in protocol.suggestions] == ["S1", "S3"]
    assert flow.machine.status == "awaiting_review"  # still the person's draft to approve
    with pytest.raises(ProtocolError, match="no suggestion 'S4'"):
        accept_suggestion(flow, "S4", by=HUMAN)
    with pytest.raises(ApprovalError):
        accept_suggestion(flow, "S1", by="agent")


def test_suggestions_only_while_awaiting_review(flow: ProjectFlow, tracker: CostTracker) -> None:
    _draft_with_suggestions(flow, tracker)
    flow.send_back("scoping", "narrower", by=HUMAN)
    with pytest.raises(TransitionError):
        accept_suggestion(flow, "S1", by=HUMAN)


def test_refusals_say_who_or_when_before_which(flow: ProjectFlow, tracker: CostTracker) -> None:
    _draft_with_suggestions(flow, tracker)
    with pytest.raises(ApprovalError):
        accept_suggestion(flow, "S99", by="agent")  # not "no suggestion": the id is not a person
    flow.send_back("scoping", "narrower", by=HUMAN)
    with pytest.raises(TransitionError, match="awaits review"):
        accept_suggestion(flow, "S99", by=HUMAN)  # not "no suggestion": the stage is wrong


def test_a_suggested_duplicate_question_is_dropped(flow: ProjectFlow, tracker: CostTracker) -> None:
    suggestions = {
        "questions": [
            {"text": "Which benchmark is used?", "answer_type": "text"},  # already drafted
            {"text": "Is compute cost reported?", "answer_type": "yes_no"},
        ]
    }
    runtime = FakeRuntime([FakeTurn.final(scoping_output(suggestions=suggestions))], tracker)
    assert run_scoping(flow, runtime, tracker).ok
    protocol = protocol_from_yaml(flow.store.read_latest("protocol")[1])  # type: ignore[index]
    assert [s.text for s in protocol.suggestions] == ["Is compute cost reported?"]


def test_a_suggestion_repeating_a_supplied_question_is_dropped(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    flow.store.add_file("mine.txt", b"- Is compute cost reported?\n")
    suggestions = {
        "questions": [
            {"text": "Is the compute cost reported?", "answer_type": "yes_no"},  # the person's
            {"text": "Which modality is used?", "answer_type": "text"},
        ]
    }
    runtime = FakeRuntime([FakeTurn.final(scoping_output(suggestions=suggestions))], tracker)
    assert run_scoping(flow, runtime, tracker, question_files=["mine.txt"]).ok
    protocol = protocol_from_yaml(flow.store.read_latest("protocol")[1])  # type: ignore[index]
    assert [(s.id, s.text) for s in protocol.suggestions] == [("S1", "Which modality is used?")]


def test_accepting_a_question_already_added_by_hand_is_refused(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    _draft_with_suggestions(flow, tracker)
    text = flow.store.read_latest("protocol")[1]  # type: ignore[index]
    flow.edit_protocol(
        text.replace(
            "\nquestions:\n",
            "\nquestions:\n- id: Q9\n  text: Is compute cost reported?\n  answer_type: yes_no\n",
            1,
        ),
        by=HUMAN,
    )
    with pytest.raises(ProtocolError, match="S1 repeats Q9"):
        accept_suggestion(flow, "S1", by=HUMAN)


def test_explore_reads_the_persons_documents(flow: ProjectFlow, tracker: CostTracker) -> None:
    add_attachment(
        flow.store, "idea.md", b"Something about feedback in writing classes.", by="dana"
    )
    runtime = FakeRuntime([FakeTurn.final(_directions())], tracker)
    outcome = explore_scoping(flow, runtime, tracker)
    assert outcome.ok
    first = runtime.tasks[0].messages[0].content
    assert "## idea.md\nSomething about feedback in writing" in first


def test_explore_reads_the_scoping_conversation_and_summary(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    store = flow.store
    store.append(
        "chat", ChatMessage(role="user", text="I teach writing to nurses.", stage="scoping")
    )
    store.append("chat", ChatMessage(role="agent", text="Which outcomes matter?", stage="scoping"))
    store.append(
        "events",
        Event(
            kind=UNDERSTOOD,
            stage="scoping",
            by="scoping-agent",
            data={"understanding": [{"label": "Population", "value": "nursing students"}]},
        ),
    )
    runtime = FakeRuntime([FakeTurn.final(_directions())], tracker)
    outcome = explore_scoping(
        flow,
        runtime,
        tracker,
        request="something on feedback",
    )
    assert outcome.ok
    first = runtime.tasks[0].messages[0].content
    assert "The conversation so far (oldest first):\nPerson: I teach writing to nurses." in first
    assert "You: Which outcomes matter?" in first
    assert "What you understood in the interview:\n- Population: nursing students" in first
    # the request is in the message once: it joins the chat only after the conversation is read
    assert first.count("something on feedback") == 1
    assert "the conversation so far" in runtime.tasks[0].system  # the prompt says to use it


def test_explore_without_a_conversation_has_none(flow: ProjectFlow, tracker: CostTracker) -> None:
    runtime = FakeRuntime([FakeTurn.final(_directions())], tracker)
    explore_scoping(flow, runtime, tracker)
    first = runtime.tasks[0].messages[0].content
    assert "The conversation so far" not in first
    assert "What you understood in the interview" not in first
