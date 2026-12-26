"""Scoping, explore first (H1-6): directions with pilot searches, and suggestions on a draft."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.connectors.base import ConnectorError, ConnectorUnavailableError, SearchPage
from literate.core.attachments import add_attachment
from literate.core.directions import directions_from_yaml
from literate.core.flow import ProjectFlow
from literate.core.machine import ApprovalError, TransitionError
from literate.core.models import ChatMessage, Event, PaperRecord
from literate.core.protocol import ProtocolError, protocol_from_yaml
from literate.runtime.base import Message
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


class Stub:
    """A connector that answers every query with a total and two papers, or raises."""

    def __init__(self, name: str, fail: Exception | None = None) -> None:
        self.name = name
        self.fail = fail
        self.queries: list[tuple[str, int]] = []
        self.closed = False

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        self.queries.append((query, limit))
        if self.fail is not None:
            raise self.fail
        records = [
            PaperRecord(
                id=f"{self.name}-{len(self.queries)}-{k}",
                title=f"Paper {k}",
                year=2024,
                abstract="x" * 900,
                source=self.name,
            )
            for k in range(2)
        ]
        return SearchPage(records=records, total=1000 * len(self.queries))

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def test_directions_with_pilots(flow: ProjectFlow, tracker: CostTracker) -> None:
    built: dict[str, Stub] = {}

    def provider(name: str) -> Stub:
        if name == "openalex":
            raise ConnectorUnavailableError("off")
        built[name] = Stub(name)
        return built[name]

    runtime = FakeRuntime([FakeTurn.final(_directions(query="long context angle{i}"))], tracker)
    outcome = explore_scoping(
        flow, runtime, tracker, request="something on LLMs", provider=provider
    )  # type: ignore[arg-type]
    assert outcome.ok and outcome.directions_version == 1
    assert list(built) == ["semantic_scholar"]  # the next database in line, used for all
    assert built["semantic_scholar"].closed
    saved = directions_from_yaml(flow.store.read_latest("directions")[1])  # type: ignore[index]
    assert saved.request == "something on LLMs"
    assert [d.id for d in saved.directions] == ["D1", "D2", "D3"]
    pilot = saved.directions[1].pilot
    assert pilot is not None and pilot.database == "semantic_scholar" and pilot.total == 2000
    assert [e.title for e in pilot.examples] == ["Paper 0", "Paper 1"]
    assert pilot.examples[0].abstract is not None and len(pilot.examples[0].abstract) == 601
    assert built["semantic_scholar"].queries[0] == ("long context angle1", 3)
    # advice only: the stage did not move; the person's words and a summary are in the chat
    assert flow.machine.status == "not_started"
    chat = flow.store.read("chat")
    assert chat[0].role == "user" and chat[0].text == "something on LLMs"
    assert "D1 Angle 1" in chat[-1].text
    assert [e.data for e in flow.store.read("events") if e.kind == EXPLORED] == [{"version": 1}]
    assert "something on LLMs" in runtime.tasks[0].messages[0].content


@pytest.mark.parametrize("database", ["semantic_scholar", "crossref"])
def test_the_query_is_worded_for_the_pilot_database(
    flow: ProjectFlow, tracker: CostTracker, database: str
) -> None:
    """#756: OpenAlex reads AND and OR; when it cannot run, the pilot goes to a database that
    reads plain words, and the agent is told so and corrected if it writes AND anyway."""

    def provider(name: str) -> Stub:
        if name != database:
            raise ConnectorUnavailableError("off")
        return Stub(name)

    seen: list[str] = []

    def script(messages: list[Message]) -> FakeTurn:
        rejected = [m.tool_result for m in messages if m.tool_result and m.tool_result.error]
        if not rejected:
            return FakeTurn.final(_directions())
        seen.append(str(rejected[0].error))
        return FakeTurn.final(_directions(query="long context angle{i}"))

    runtime = FakeRuntime(script, tracker)
    outcome = explore_scoping(flow, runtime, tracker, provider=provider)  # type: ignore[arg-type]
    assert outcome.ok
    (task,) = runtime.tasks
    assert f"query for {database}" in task.system
    assert ("hyphenated word with a space" in task.system) == (database == "semantic_scholar")
    assert "no AND, OR, NOT, brackets or *" in task.system
    assert "AND and OR are allowed" not in task.system
    (feedback,) = seen  # the AND queries were refused once, then the plain ones passed
    assert "/query: " in feedback and "the query holds AND" in feedback
    assert "reads as words to match" in feedback


def test_a_star_in_an_openalex_query_is_refused(flow: ProjectFlow, tracker: CostTracker) -> None:
    """#756 review: OpenAlex refuses a *, so a pilot query with one would lose its count."""
    seen: list[str] = []

    def script(messages: list[Message]) -> FakeTurn:
        rejected = [m.tool_result for m in messages if m.tool_result and m.tool_result.error]
        if not rejected:
            return FakeTurn.final(_directions(query="predict* angle{i}"))
        seen.append(str(rejected[0].error))
        return FakeTurn.final(_directions(query="predict OR prediction angle{i}"))

    outcome = explore_scoping(flow, FakeRuntime(script, tracker), tracker, provider=Stub)  # type: ignore[arg-type]
    assert outcome.ok
    (feedback,) = seen
    assert "holds a *, which openalex does not take" in feedback


def test_openalex_queries_may_use_and_or(flow: ProjectFlow, tracker: CostTracker) -> None:
    runtime = FakeRuntime([FakeTurn.final(_directions())], tracker)
    outcome = explore_scoping(flow, runtime, tracker, provider=Stub)  # type: ignore[arg-type]
    assert outcome.ok
    (task,) = runtime.tasks
    assert (
        "query for openalex" in task.system and "AND and OR are allowed, but no *." in task.system
    )


def test_a_pilot_that_fails_says_why(flow: ProjectFlow, tracker: CostTracker) -> None:
    def provider(name: str) -> Stub:
        return Stub(name, fail=ConnectorError("openalex: HTTP 503"))

    runtime = FakeRuntime([FakeTurn.final(_directions(2))], tracker)
    explore_scoping(flow, runtime, tracker, provider=provider)  # type: ignore[arg-type]
    saved = directions_from_yaml(flow.store.read_latest("directions")[1])  # type: ignore[index]
    assert all(d.pilot and d.pilot.reason == "openalex: HTTP 503" for d in saved.directions)


def test_no_database_can_run(flow: ProjectFlow, tracker: CostTracker) -> None:
    def provider(name: str) -> Stub:
        raise ConnectorUnavailableError("turned off for this review")

    runtime = FakeRuntime([FakeTurn.final(_directions(2))], tracker)
    explore_scoping(flow, runtime, tracker, provider=provider)  # type: ignore[arg-type]
    saved = directions_from_yaml(flow.store.read_latest("directions")[1])  # type: ignore[index]
    reason = saved.directions[0].pilot.reason  # type: ignore[union-attr]
    assert reason is not None and reason.startswith("no database can run for this review")
    (task,) = runtime.tasks  # no database: the query is for any, with AND and OR, and no rules
    assert "query for a bibliographic database" in task.system
    assert "AND and OR are allowed." in task.system and task.output_rules is None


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
    outcome = explore_scoping(flow, runtime, tracker, provider=lambda name: Stub(name))  # type: ignore[arg-type,return-value]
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
    outcome = explore_scoping(flow, runtime, tracker, provider=lambda name: Stub(name))  # type: ignore[arg-type]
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
        provider=lambda name: Stub(name),  # type: ignore[arg-type]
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
    explore_scoping(flow, runtime, tracker, provider=lambda name: Stub(name))  # type: ignore[arg-type]
    first = runtime.tasks[0].messages[0].content
    assert "The conversation so far" not in first
    assert "What you understood in the interview" not in first
