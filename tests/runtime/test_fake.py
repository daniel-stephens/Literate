"""The fake runtime through the tool-use loop (issue #8, H0-4)."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from literate.core.store import ProjectStore
from literate.runtime.base import (
    LAST_TURN,
    MAX_CORRECTIONS,
    SUBMIT_TOOL,
    AgentRuntime,
    AgentTask,
    Message,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn

SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
    "required": ["questions"],
}


class Tools:
    """A tiny executor: `read_brief` works, `explode` raises, anything else is unknown."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    def call(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        if call.name == "read_brief":
            return ToolResult(call_id=call.id, name=call.name, output="The brief text.")
        if call.name == "explode":
            raise RuntimeError("tool crashed")
        return ToolResult(call_id=call.id, name=call.name, error=f"unknown tool {call.name}")


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


@pytest.fixture
def tracker(store: ProjectStore) -> CostTracker:
    return CostTracker(store, budget_usd=10.0, prices={"fake-1": (1.0, 2.0)})


def _task(**overrides: object) -> AgentTask:
    base: dict[str, object] = {
        "system": "Draft questions.",
        "messages": [Message(role="user", content="Go.")],
        "tools": [ToolSpec(name="read_brief", description="Read the brief")],
        "output_schema": SCHEMA,
        "max_turns": 3,
        "budget_remaining_usd": 10.0,
        "stage": "scoping",
        "protocol_version": 1,
    }
    return AgentTask.model_validate({**base, **overrides})


def test_fake_is_a_runtime(tracker: CostTracker) -> None:
    runtime = FakeRuntime([], tracker)
    assert isinstance(runtime, AgentRuntime)
    assert runtime.name == "fake"


def test_happy_path_with_tool_calls(tracker: CostTracker, store: ProjectStore) -> None:
    call = ToolCall(id="c1", name="read_brief", arguments={})
    runtime = FakeRuntime(
        [FakeTurn.calls(call, tokens_in=100, tokens_out=10), FakeTurn.final({"questions": ["q1"]})],
        tracker,
    )
    tools = Tools()
    result = runtime.run(_task(), tools)
    assert result.ok
    assert result.stop_reason == "completed"
    assert result.output == {"questions": ["q1"]}
    assert result.error is None
    assert result.turns == 2
    assert [c.name for c in tools.calls] == ["read_brief"]
    assert len(result.trace) == 1
    assert result.trace[0].turn == 1
    assert result.trace[0].result.output == "The brief text."
    assert result.usage.calls == 2
    assert result.usage.tokens_in == 200 and result.usage.tokens_out == 60
    assert result.model == "fake-1" and result.runtime == "fake"
    # every turn is a recorded LLM call with stage, prompt hash and protocol version
    costs = store.read("costs")
    assert len(costs) == 2
    assert {c.stage for c in costs} == {"scoping"}
    assert {c.protocol_version for c in costs} == {1}
    assert len({c.prompt_hash for c in costs}) == 1
    assert (
        result.cost_usd
        == pytest.approx(sum(c.usd for c in costs))
        == pytest.approx((200 * 1.0 + 60 * 2.0) / 1e6)
    )
    assert runtime.tasks == [_task()]


def test_tool_error_is_reported(tracker: CostTracker) -> None:
    turns = [
        FakeTurn.calls(ToolCall(id="c1", name="explode"), ToolCall(id="c2", name="nope")),
        FakeTurn.final({"questions": ["q1"]}),
    ]
    tools = Tools()
    result = FakeRuntime(turns, tracker).run(_task(), tools)
    assert result.ok  # the loop continued with the errors as tool results
    assert [t.result.error for t in result.trace] == [
        "RuntimeError: tool crashed",
        "unknown tool nope",
    ]
    assert all(t.result.output is None for t in result.trace)
    assert len(tools.calls) == 2


def test_invalid_output(tracker: CostTracker) -> None:
    result = FakeRuntime([FakeTurn.final({"questions": []})], tracker).run(_task(), Tools())
    assert not result.ok
    assert result.stop_reason == "invalid_output"
    assert result.output == {"questions": []}  # the raw output is kept for the record
    assert result.error is not None and "questions" in result.error
    # with no schema, anything goes, including a deliberate None
    free = FakeRuntime([FakeTurn.final(None)], tracker).run(_task(output_schema=None), Tools())
    assert free.ok and free.output is None


def test_invalid_output_gets_a_correction_turn(tracker: CostTracker) -> None:
    seen: list[list[Message]] = []

    def script(messages: list[Message]) -> FakeTurn:
        seen.append(list(messages))
        rejected = [m.tool_result for m in messages if m.tool_result and m.tool_result.error]
        if not rejected:
            return FakeTurn.final({"questions": []})
        return FakeTurn.final({"questions": [str(rejected[0].error)[:9]]})

    result = FakeRuntime(script, tracker).run(_task(), Tools())
    assert result.ok and result.output == {"questions": ["rejected:"]}
    assert result.turns == 2 and result.usage.calls == 2
    feedback = seen[1][-1].tool_result
    assert feedback is not None and feedback.name == SUBMIT_TOOL
    assert "rejected:" in str(feedback.error) and "questions" in str(feedback.error)
    assert [t.call.name for t in result.trace] == [SUBMIT_TOOL]


def test_invalid_output_after_max_corrections(tracker: CostTracker) -> None:
    script = [FakeTurn.final({"questions": []})] * (MAX_CORRECTIONS + 2)
    result = FakeRuntime(script, tracker).run(_task(max_turns=10), Tools())
    assert result.stop_reason == "invalid_output"
    assert result.turns == MAX_CORRECTIONS + 1 and result.usage.calls == MAX_CORRECTIONS + 1
    assert result.cost_usd == pytest.approx(tracker.spent_usd)


def test_correction_turns_respect_max_turns_and_budget(
    tracker: CostTracker, store: ProjectStore
) -> None:
    script = [FakeTurn.final({"questions": []}), FakeTurn.final({"questions": ["ok"]})]
    capped = FakeRuntime(script, tracker).run(_task(max_turns=1), Tools())
    assert capped.stop_reason == "invalid_output" and capped.usage.calls == 1
    assert "not corrected within 1 turns" in (capped.error or "")
    poor = CostTracker(store, budget_usd=10.0, prices={"fake-1": (1.0, 2.0)})
    one_call = poor.cost_of("fake-1", 100, 50)
    broke = FakeRuntime(script, poor).run(
        _task(budget_remaining_usd=one_call * 1.5, max_output_tokens=50), Tools()
    )
    assert broke.stop_reason == "budget" and broke.usage.calls == 1


def test_scripted_error(tracker: CostTracker, store: ProjectStore) -> None:
    result = FakeRuntime([FakeTurn.failure("503 from the API")], tracker).run(_task(), Tools())
    assert result.stop_reason == "error"
    assert result.error == "503 from the API"
    assert result.output is None
    assert result.turns == 1
    assert len(store.read("costs")) == 1  # the failed call still cost something and is recorded
    empty = FakeRuntime([FakeTurn()], tracker).run(_task(), Tools())
    assert empty.stop_reason == "error" and "no tool calls" in str(empty.error)
    exhausted = FakeRuntime([], tracker).run(_task(), Tools())
    assert exhausted.stop_reason == "error" and "ran out" in str(exhausted.error)


def test_max_turns(tracker: CostTracker) -> None:
    call = ToolCall(id="c", name="read_brief")
    turns = [FakeTurn.calls(call)] * 5 + [FakeTurn.final({"questions": ["q"]})]
    result = FakeRuntime(turns, tracker).run(_task(max_turns=3), Tools())
    assert result.stop_reason == "max_turns"
    assert result.turns == 3
    assert len(result.trace) == 3
    assert result.output is None
    assert result.usage.calls == 3


def test_budget_exceeded(store: ProjectStore) -> None:
    tight = CostTracker(store, budget_usd=0.001, prices={"fake-1": (1.0, 2.0)})
    call = ToolCall(id="c", name="read_brief")
    turns = [
        FakeTurn.calls(call, tokens_in=100, tokens_out=10),
        FakeTurn.final({"questions": ["q"]}),
    ]
    tools = Tools()
    # estimate per turn: ~ (len(prompt)/4 * 1.0 + 4096 * 2.0) / 1e6 ≈ 0.0082 > 0.001
    result = FakeRuntime(turns, tight).run(_task(), tools)
    assert result.stop_reason == "budget"
    assert result.error is not None and "past the budget" in result.error
    assert result.turns == 0
    assert tools.calls == []  # nothing was executed
    assert store.read("costs") == []
    # a budget that allows the first turn but not the second stops after the first: the first turn
    # really costs 0.003 (1000 in + 1000 out), after which another ~0.0082 estimate crosses 0.009
    turns = [
        FakeTurn.calls(call, tokens_in=1000, tokens_out=1000),
        FakeTurn.final({"questions": ["q"]}),
    ]
    one_turn = CostTracker(store, budget_usd=0.009, prices={"fake-1": (1.0, 2.0)})
    result = FakeRuntime(turns, one_turn).run(_task(max_output_tokens=4096), Tools())
    assert result.stop_reason == "budget"
    assert result.turns == 1
    assert len(result.trace) == 1


def test_task_budget_is_enforced(tracker: CostTracker, store: ProjectStore) -> None:
    """The task's own cap stops the run even when the run-wide budget has room."""
    call = ToolCall(id="c", name="read_brief")
    turns = [
        FakeTurn.calls(call, tokens_in=1000, tokens_out=1000),  # really costs 0.003
        FakeTurn.final({"questions": ["q"]}),
    ]
    result = FakeRuntime(turns, tracker).run(_task(budget_remaining_usd=0.009), Tools())
    assert result.stop_reason == "budget"
    assert result.turns == 1
    assert result.error is not None and "its cap" in result.error
    assert tracker.remaining() > 9.0  # the run-wide budget was not the limit
    assert len(store.read("costs")) == 1
    generous = FakeRuntime(turns, tracker).run(_task(budget_remaining_usd=1.0), Tools())
    assert generous.ok


def test_estimate_grows_with_tool_results(store: ProjectStore) -> None:
    """A turn after a huge tool result is refused even though the first turn was cheap."""
    prices = {"fake-1": (100.0, 0.0)}  # input-priced only, so the estimate tracks prompt size
    call = ToolCall(id="c", name="big")

    class Big:
        def call(self, call: ToolCall) -> ToolResult:
            return ToolResult(call_id=call.id, name=call.name, output="x" * 400_000)  # ~100k tokens

    turns = [FakeTurn.calls(call, tokens_in=10, tokens_out=1), FakeTurn.final({"questions": ["q"]})]
    tight = CostTracker(store, budget_usd=5.0, prices=prices)  # 100k tokens * $100/M = $10 > $5
    result = FakeRuntime(turns, tight).run(_task(max_output_tokens=1), Big())
    assert result.stop_reason == "budget"
    assert result.turns == 1  # the first, small call went through; the grown second one did not


def test_fake_turn_is_one_kind() -> None:
    with pytest.raises(ValueError, match="not several"):
        FakeTurn(tool_calls=[ToolCall(id="c", name="t")], output={}, has_output=True)
    with pytest.raises(ValueError, match="not several"):
        FakeTurn(error="x", output={}, has_output=True)


def test_callable_script_reacts_to_tool_results(tracker: CostTracker) -> None:
    def script(messages: list[Message]) -> FakeTurn:
        results = [m.tool_result for m in messages if m.role == "tool" and m.tool_result]
        if not results:
            return FakeTurn.calls(ToolCall(id="c1", name="read_brief"))
        return FakeTurn.final({"questions": [str(results[0].output)]})

    result = FakeRuntime(script, tracker).run(_task(), Tools())
    assert result.ok
    assert result.output == {"questions": ["The brief text."]}


def test_fake_runtime_never_touches_the_network(
    tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    result = FakeRuntime([FakeTurn.final({"questions": ["q"]})], tracker).run(_task(), Tools())
    assert result.ok


def test_a_callable_script_that_stops_after_a_rejection_is_invalid_output(
    tracker: CostTracker,
) -> None:
    def script(messages: list[Message]) -> FakeTurn | None:
        if any(m.tool_result for m in messages):
            return None  # the script gives up instead of correcting
        return FakeTurn.final({"questions": []})

    result = FakeRuntime(script, tracker).run(_task(), Tools())
    assert result.stop_reason == "invalid_output" and result.output == {"questions": []}
    assert result.error is not None and "questions" in result.error and result.turns == 1


def test_a_rejection_does_not_double_a_full_stop() -> None:
    from literate.runtime.base import rejection

    assert rejection("bad value.") == f"rejected: bad value. Fix this and call {SUBMIT_TOOL} again."


def test_output_rules_get_a_correction_turn(tracker: CostTracker) -> None:
    rules = {"properties": {"questions": {"items": {"pattern": "[?]$"}}}}
    script = [FakeTurn.final({"questions": ["Why"]}), FakeTurn.final({"questions": ["Why?"]})]
    result = FakeRuntime(script, tracker).run(_task(output_rules=rules), Tools())
    assert result.ok and result.output == {"questions": ["Why?"]} and result.turns == 2
    assert "does not match '[?]$'" in str(result.trace[0].result.error)


def test_the_script_sees_the_last_turn_notice(tracker: CostTracker) -> None:
    seen: list[str] = []

    def script(messages: list[Message]) -> FakeTurn:
        seen.append(messages[-1].content)
        if len(seen) < 3:
            return FakeTurn.calls(ToolCall(id=f"c{len(seen)}", name="read_brief"))
        return FakeTurn.final({"questions": ["Why?"]})

    result = FakeRuntime(script, tracker).run(_task(max_turns=3), Tools())
    assert result.ok and seen[2] == LAST_TURN and LAST_TURN not in seen[:2]
    seen.clear()
    free = FakeRuntime(script, tracker)
    assert free.run(_task(output_schema=None, max_turns=3), Tools()).ok
    assert LAST_TURN not in seen  # no schema: no notice, even on the last of several turns


def test_when_a_notice_is_due() -> None:
    from literate.runtime.base import last_turn_notice

    task = _task(max_turns=3)
    assert last_turn_notice(task, 3) is not None and last_turn_notice(task, 2) is None
    assert last_turn_notice(_task(max_turns=3, output_schema=None), 3) is None
    assert last_turn_notice(_task(max_turns=1), 1) is None


def test_the_notice_counts_towards_the_estimate(
    tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    import literate.runtime.fake as fake_module

    estimated: list[list[Message]] = []
    real = fake_module.task_text

    def spy(task: AgentTask, messages: list[Message]) -> str:
        estimated.append(list(messages))
        return real(task, messages)

    monkeypatch.setattr(fake_module, "task_text", spy)
    script = [
        FakeTurn.calls(ToolCall(id="c1", name="read_brief")),
        FakeTurn.final({"questions": ["Why?"]}),
    ]
    assert FakeRuntime(script, tracker).run(_task(max_turns=2), Tools()).ok
    assert estimated[-1][-1].content == LAST_TURN  # the last turn's estimate includes it
    assert all(m.content != LAST_TURN for m in estimated[0])
