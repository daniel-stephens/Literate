"""Building an agent task from the project (issue H1-1)."""

from pathlib import Path

import pytest

from literate.core.brief import BriefMissingError
from literate.core.flow import ProjectFlow
from literate.core.store import ProjectStore
from literate.runtime.base import AgentRuntime, Message, ToolCall, ToolExecutor
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.stages.base import BRIEF_HEADING, NOTES_HEADING, build_task
from literate.tools.registry import TOOL_CALL_EVENT, StageTools, Tool, ToolRegistry

HUMAN = "dana"


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


def test_build_task(flow: ProjectFlow) -> None:
    store = flow.store
    store.update_meta(protocol_version=3)
    tracker = CostTracker(store, budget_usd=5.0)
    task, tools = build_task(
        store,
        "scoping",
        "You draft the protocol.",
        tracker,
        messages=[Message(role="user", content="start")],
        output_schema={"type": "object"},
        model="fake-1",
        max_turns=4,
        max_output_tokens=512,
        seed=7,
    )
    assert isinstance(tools, StageTools) and isinstance(tools, ToolExecutor)
    assert tools.checkpoint == "scoping"
    assert task.system.startswith("You draft the protocol.\n\n")
    latest = store.read_latest("brief")
    assert latest is not None
    assert f"{BRIEF_HEADING} (v{latest[0]})" in task.system and latest[1].rstrip() in task.system
    assert NOTES_HEADING not in task.system  # no send-back notes yet
    assert [m.content for m in task.messages] == ["start"]
    assert [t.name for t in task.tools] == [s.name for s in tools.specs()]
    assert {t.name for t in task.tools} == {
        "list_papers",
        "read_brief",
        "read_paper_pages",
        "read_protocol",
        "search_paper_text",
    }
    assert task.output_schema == {"type": "object"} and task.model == "fake-1"
    assert task.max_turns == 4 and task.max_output_tokens == 512 and task.seed == 7
    assert task.stage == "scoping" and task.protocol_version == 3
    assert task.budget_remaining_usd == 5.0
    # send-back notes appear, oldest first; the budget follows the tracker
    flow.start_drafting("scoping")
    flow.submit("scoping")
    flow.send_back("scoping", "add a question on cost", by=HUMAN)
    flow.start_drafting("scoping")
    flow.submit("scoping")
    flow.send_back("scoping", "shorter criteria", by=HUMAN)
    before = tracker.remaining()
    tracker.record(
        runtime="fake",
        model="gpt-4o",
        tokens_in=100_000,
        tokens_out=10_000,
        stage="scoping",
        prompt_hash="h",
    )
    task, _ = build_task(store, "scoping", "sys", tracker)
    assert task.system.index(NOTES_HEADING) > task.system.index(BRIEF_HEADING)
    notes = task.system.split(NOTES_HEADING)[1]
    assert notes.index("- add a question on cost") < notes.index("- shorter criteria")
    assert task.budget_remaining_usd == tracker.remaining() < before
    # a different registry and checkpoint
    registry = ToolRegistry([Tool(name="record_answer", description="x", fn=lambda c, a: "ok")])
    task, tools = build_task(store, "review", "sys", tracker, registry=registry)
    assert [t.name for t in task.tools] == ["record_answer"]
    with pytest.raises(ValueError, match="no tool allowlist"):
        build_task(store, "done", "sys", tracker)


def test_build_task_without_brief(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "bare", "Bare", "scoping")
    tracker = CostTracker(store, budget_usd=1.0)
    with pytest.raises(BriefMissingError, match="no brief"):
        build_task(store, "scoping", "sys", tracker)


def test_task_runs_through_the_fake_runtime(flow: ProjectFlow) -> None:
    store = flow.store
    tracker = CostTracker(store, budget_usd=5.0)
    task, tools = build_task(store, "scoping", "sys", tracker, output_schema={"type": "object"})
    runtime: AgentRuntime = FakeRuntime(
        [
            FakeTurn.calls(
                ToolCall(id="1", name="read_brief"), ToolCall(id="2", name="record_decision")
            ),
            FakeTurn.final({"questions": []}),
        ],
        tracker,
    )
    result = runtime.run(task, tools)
    assert result.ok
    assert result.trace[0].result.output["version"] == store.read_latest("brief")[0]  # type: ignore[index]
    assert "not available" in (result.trace[1].result.error or "")  # filter tool, not at scoping
    assert len([e for e in store.read("events") if e.kind == TOOL_CALL_EVENT]) == 2
    assert len(store.read("costs")) == 2 and task.budget_remaining_usd == 5.0
