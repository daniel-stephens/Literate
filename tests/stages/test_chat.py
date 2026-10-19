"""The project chat with the fake runtime (issue H1-3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import jsonschema
import pytest

from literate.core.flow import ProjectFlow
from literate.runtime.base import AgentResult, AgentTask, ToolCall, ToolExecutor
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.base import AGENT_RUN
from literate.stages.chat import (
    ACTION_PROPOSED,
    AGENT_ID,
    CHAT_OUTPUT_SCHEMA,
    HISTORY,
    MAX_MESSAGE,
    chat_turn,
)
from literate.tools.allowlists import READ_TOOLS

HUMAN = "dana"


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _turn(flow: ProjectFlow, tracker: CostTracker, text: str, *turns: FakeTurn) -> Any:
    runtime = FakeRuntime(list(turns), tracker)
    return chat_turn(flow, runtime, tracker, text), runtime


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


def test_reply_is_recorded(flow: ProjectFlow, tracker: CostTracker) -> None:
    events_before = [e.kind for e in flow.store.read("events")]
    reply, runtime = _turn(
        flow, tracker, "What is this review about?", FakeTurn.final({"reply": "LLM evaluation."})
    )
    assert reply.ok and reply.reply == "LLM evaluation." and reply.action is None
    chat = flow.store.read("chat")
    assert [(m.role, m.text, m.stage) for m in chat] == [
        ("user", "What is this review about?", "scoping"),
        ("agent", "LLM evaluation.", "scoping"),
    ]
    (run,) = _events(flow, AGENT_RUN)
    assert run.stage == "chat" and run.by == AGENT_ID and run.data["stop_reason"] == "completed"
    # no transition happened
    new_kinds = [e.kind for e in flow.store.read("events")][len(events_before) :]
    assert new_kinds == [AGENT_RUN]
    # what the agent saw: the brief, where the project is, read tools only
    (task,) = runtime.tasks
    assert "# Brief: Demo review" in task.system and "scoping (not_started)" in task.system
    assert {t.name for t in task.tools} <= READ_TOOLS
    assert task.messages[-1].content == "What is this review about?"


def test_history_window(flow: ProjectFlow, tracker: CostTracker) -> None:
    for n in range(HISTORY + 5):
        _turn(flow, tracker, f"message {n}", FakeTurn.final({"reply": f"reply {n}"}))
    _, runtime = _turn(flow, tracker, "latest", FakeTurn.final({"reply": "ok"}))
    messages = runtime.tasks[0].messages
    assert len(messages) == HISTORY + 1
    assert messages[0].content == "message 15" and messages[1].role == "assistant"
    assert messages[-1].content == "latest"


def test_tools_are_read_only(flow: ProjectFlow, tracker: CostTracker) -> None:
    reply, _ = _turn(
        flow,
        tracker,
        "Show me the brief",
        FakeTurn.calls(ToolCall(id="c1", name="read_brief")),
        FakeTurn.calls(ToolCall(id="c2", name="write_draft", arguments={"text": "x"})),
        FakeTurn.final({"reply": "Here it is."}),
    )
    assert reply.ok
    calls = _events(flow, "tool.call")
    assert [(e.data["tool"], e.data["ok"]) for e in calls] == [
        ("read_brief", True),
        ("write_draft", False),
    ]
    assert "not available at checkpoint 'chat'" in calls[1].data["error"]


@pytest.mark.parametrize(
    ("action", "kind", "command"),
    [
        (
            {"kind": "run", "checkpoint": "scoping", "request": "add a question on cost"},
            "run",
            "literate run demo scoping --request 'add a question on cost'",
        ),
        ({"kind": "run", "checkpoint": "scoping"}, "run", "literate run demo scoping"),
        (
            {"kind": "send_back", "checkpoint": "scoping", "note": "shorter criteria"},
            "send_back",
            "literate send-back demo scoping --note 'shorter criteria'",
        ),
    ],
)
def test_action_is_proposed_not_done(
    flow: ProjectFlow, tracker: CostTracker, action: dict[str, Any], kind: str, command: str
) -> None:
    status = flow.machine.status
    reply, _ = _turn(
        flow, tracker, "please", FakeTurn.final({"reply": "Run this.", "action": action})
    )
    assert reply.ok and reply.action is not None
    assert reply.action.kind == kind and reply.action.command == command
    (proposed,) = _events(flow, ACTION_PROPOSED)
    assert proposed.data["command"] == command and proposed.by == AGENT_ID
    assert flow.machine.status == status and _events(flow, "stage.start_drafting")[-1].stage == (
        "project"
    )


@pytest.mark.parametrize(
    "action",
    [
        {"kind": "approve", "checkpoint": "scoping"},
        {"kind": "run", "checkpoint": "project"},
        {"kind": "run", "checkpoint": "done"},
        {"kind": "send_back", "checkpoint": "scoping"},
        {"kind": "send_back", "checkpoint": "scoping", "note": " "},
        {"kind": "run", "checkpoint": "scoping", "by": "auto"},
    ],
)
def test_schema_refuses_other_actions(action: dict[str, Any]) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"reply": "ok", "action": action}, CHAT_OUTPUT_SCHEMA)


def test_quoting_in_commands(flow: ProjectFlow, tracker: CostTracker) -> None:
    action = {"kind": "send_back", "checkpoint": "scoping", "note": "don't; rm -rf x"}
    reply, _ = _turn(flow, tracker, "x", FakeTurn.final({"reply": "ok", "action": action}))
    assert reply.action.command == (
        "literate send-back demo scoping --note 'don'\"'\"'t; rm -rf x'"
    )


@pytest.mark.parametrize(
    ("turns", "stop_reason"),
    [
        ([FakeTurn.failure("HTTP 500")], "error"),
        ([FakeTurn.final({"reply": "ok", "action": {"kind": "approve"}})], "invalid_output"),
        ([FakeTurn.final({"answer": "wrong key"})], "invalid_output"),
    ],
)
def test_failed_turn(
    flow: ProjectFlow, tracker: CostTracker, turns: list[FakeTurn], stop_reason: str
) -> None:
    status = flow.machine.status
    reply, _ = _turn(flow, tracker, "hello", *turns)
    assert not reply.ok and reply.stop_reason == stop_reason and reply.reason is not None
    chat = flow.store.read("chat")
    assert [m.role for m in chat] == ["user", "system"]
    assert chat[1].text.startswith("The chat agent could not answer: ")
    assert flow.machine.status == status and _events(flow, ACTION_PROPOSED) == []
    assert _events(flow, AGENT_RUN)[-1].data["stop_reason"] == stop_reason


def test_budget(flow: ProjectFlow) -> None:
    tracker = CostTracker(flow.store, budget_usd=0.0001)
    runtime = FakeRuntime([FakeTurn.final({"reply": "ok"})], tracker, model="gpt-4o")
    reply = chat_turn(flow, runtime, tracker, "hello")
    assert not reply.ok and reply.stop_reason == "budget"


class _Exploding:
    name = "boom"

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        raise RuntimeError("adapter bug")


def test_runtime_exception(flow: ProjectFlow, tracker: CostTracker) -> None:
    reply = chat_turn(flow, _Exploding(), tracker, "hello")
    assert not reply.ok and reply.reason == "error: runtime raised RuntimeError: adapter bug"
    assert _events(flow, AGENT_RUN)[-1].data["runtime"] == "boom"
    assert flow.store.read("chat")[-1].role == "system"


@pytest.mark.parametrize("text", ["", "   ", "x" * (MAX_MESSAGE + 1)])
def test_bad_message(flow: ProjectFlow, tracker: CostTracker, text: str) -> None:
    runtime = FakeRuntime([FakeTurn.final({"reply": "ok"})], tracker)
    with pytest.raises(ValueError, match="chat message"):
        chat_turn(flow, runtime, tracker, text)
    assert flow.store.read("chat") == [] and runtime.tasks == []


def test_system_messages_reach_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    _turn(flow, tracker, "first", FakeTurn.failure("HTTP 500"))
    _, runtime = _turn(flow, tracker, "again", FakeTurn.final({"reply": "ok"}))
    contents = [m.content for m in runtime.tasks[0].messages]
    assert contents[0] == "first" and contents[1].startswith("[system] The chat agent")
