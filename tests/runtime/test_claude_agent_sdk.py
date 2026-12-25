"""The claude_agent_sdk runtime with a fake SDK: no CLI, no model, no network (issue H5-5b)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from literate.core.store import ProjectStore
from literate.runtime.base import (
    MAX_CORRECTIONS,
    TRANSCRIPT_NOTE,
    AgentTask,
    Message,
    ToolCall,
    ToolResult,
    ToolSpec,
    transcript,
)
from literate.runtime.claude_agent_sdk_adapter import ClaudeAgentSdkRuntime
from literate.runtime.cost import CostTracker
from literate.runtime.select import make_runtime

SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}
LEAKY = "connection refused for key sk-proj-abcd1234****WXYZ"


class ResultMessage(SimpleNamespace):
    """Named like the SDK's, which is how the adapter recognises the final message."""


class FakeSdk:
    """Stands in for ``claude_agent_sdk``; ``script`` plays the agent against the bridged tools."""

    def __init__(self, script: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]) -> None:
        self.script = script
        self.options: Any = None

    def tool(self, name: str, description: str, schema: dict[str, Any]) -> Any:
        return lambda handler: SimpleNamespace(name=name, schema=schema, handler=handler)

    def create_sdk_mcp_server(self, name: str, tools: list[Any]) -> Any:
        return {"name": name, "tools": {t.name: t for t in tools}}

    def ClaudeAgentOptions(self, **kw: Any) -> Any:  # noqa: N802 - mirrors the SDK class
        return SimpleNamespace(**kw)

    async def query(
        self, *, prompt: AsyncIterator[dict[str, Any]], options: Any
    ) -> AsyncIterator[Any]:
        self.options = options
        self.sent = [m async for m in prompt]  # streaming input, as SDK MCP tools need
        self.prompt = "".join(m["message"]["content"] for m in self.sent)
        tools = options.mcp_servers["literate"]["tools"]
        final = await self.script(tools)
        yield SimpleNamespace(kind="assistant")
        yield ResultMessage(**final)


class Executor:
    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    def call(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        if call.name == "boom":
            raise RuntimeError(LEAKY)
        if call.arguments.get("bad"):
            return ToolResult(call_id=call.id, name=call.name, error="no such paper")
        return ToolResult(call_id=call.id, name=call.name, output={"papers": ["p-1"]})


@pytest.fixture
def tracker(tmp_path: Path) -> CostTracker:
    return CostTracker(ProjectStore.create(tmp_path, "sdk", "SDK", "scoping"), budget_usd=5.0)


def _task(**overrides: Any) -> AgentTask:
    values: dict[str, Any] = {
        "system": "You review papers.",
        "messages": [Message(role="user", content="Answer Q1.")],
        "tools": [
            ToolSpec(name="list_papers", description="List papers."),
            ToolSpec(name="boom", description="Fails."),
        ],
        "output_schema": SCHEMA,
        "max_turns": 6,
        "budget_remaining_usd": 2.0,
        "stage": "review",
        "protocol_version": 1,
    }
    values.update(overrides)
    return AgentTask(**values)


def _final(**kw: Any) -> dict[str, Any]:
    base = {
        "subtype": "success",
        "num_turns": 3,
        "total_cost_usd": 0.0123,
        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 200, "output_tokens": 300},
    }
    base.update(kw)
    return base


def test_a_run_calls_tools_through_the_executor_and_submits(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        listed = await tools["list_papers"].handler({})
        assert '"p-1"' in listed["content"][0]["text"]
        failed = await tools["list_papers"].handler({"bad": True})
        assert failed["is_error"] and "no such paper" in failed["content"][0]["text"]
        crashed = await tools["boom"].handler({})
        assert crashed["is_error"] and "sk-***" in crashed["content"][0]["text"]
        assert "abcd1234" not in crashed["content"][0]["text"]
        await tools["submit_output"].handler({"answer": "LongBench"})
        return _final()

    sdk = FakeSdk(agent)
    executor = Executor()
    result = ClaudeAgentSdkRuntime(tracker, sdk=sdk).run(_task(), executor)
    assert (
        result.ok and result.stop_reason == "completed" and result.output == {"answer": "LongBench"}
    )
    assert [c.name for c in executor.calls] == ["list_papers", "list_papers", "boom"]
    assert len(result.trace) == 3 and result.turns == 3 and result.runtime == "claude_agent_sdk"
    assert result.usage.tokens_in == 1200 and result.usage.tokens_out == 300
    (cost,) = tracker._store.read("costs")  # type: ignore[attr-defined]
    assert cost.runtime == "claude_agent_sdk" and cost.stage == "review" and cost.usd >= 0.0123
    assert result.cost_usd == cost.usd
    options = sdk.options
    assert options.tools == [] and options.permission_mode == "dontAsk"
    assert options.allowed_tools == [
        "mcp__literate__list_papers",
        "mcp__literate__boom",
        "mcp__literate__submit_output",
    ]
    assert options.max_budget_usd == 2.0 and options.max_turns == 6
    assert "submit_output" in options.system_prompt and sdk.prompt == "Answer Q1."


def test_a_history_that_starts_with_the_agent_is_sent_labelled(tracker: CostTracker) -> None:
    # #668 (review of #727, R1-1): the scoping interview opens with the agent's own messages
    opened = [
        Message(role="assistant", content="Let's pin down what this review should do."),
        Message(role="assistant", content="First: what will this review feed into?"),
        Message(role="user", content="A section of a NIST report."),
    ]

    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        await tools["submit_output"].handler({"answer": "noted"})
        return _final()

    sdk = FakeSdk(agent)
    result = ClaudeAgentSdkRuntime(tracker, sdk=sdk).run(_task(messages=opened), Executor())
    assert result.ok
    assert sdk.prompt == transcript(opened)
    assert sdk.prompt.startswith(TRANSCRIPT_NOTE)
    assert "You: First: what will this review feed into?" in sdk.prompt
    assert sdk.prompt.endswith("Person: A section of a NIST report.")


def test_an_invalid_submission_is_reported_and_can_be_corrected(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        bad = await tools["submit_output"].handler({"answer": 3})
        assert (
            bad["is_error"] and "does not match the schema at answer" in bad["content"][0]["text"]
        )
        return _final()

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), Executor())
    assert result.stop_reason == "invalid_output" and "at answer" in (result.error or "")

    async def corrected(tools: dict[str, Any]) -> dict[str, Any]:
        await tools["submit_output"].handler({"answer": 3})
        await tools["submit_output"].handler({"answer": "fixed"})
        again = await tools["submit_output"].handler({"answer": "later"})
        assert again["is_error"] and "already submitted" in again["content"][0]["text"]
        return _final()

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(corrected)).run(_task(), Executor())
    assert result.ok and result.output == {"answer": "fixed"}


def test_submissions_after_the_last_correction_are_refused(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        for _ in range(MAX_CORRECTIONS + 1):
            bad = await tools["submit_output"].handler({"answer": 3})
            assert bad["is_error"] and "rejected:" in bad["content"][0]["text"]
        late = await tools["submit_output"].handler({"answer": "fixed"})
        assert late["is_error"] and "no more corrections" in late["content"][0]["text"]
        return _final()

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), Executor())
    assert result.stop_reason == "invalid_output" and result.output is None
    assert "does not match the schema at answer" in (result.error or "")


def test_max_turns_after_a_rejection_reports_the_rejection(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        await tools["submit_output"].handler({"answer": 3})
        return _final(subtype="error_max_turns")

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), Executor())
    assert result.stop_reason == "invalid_output"
    assert "at answer" in (result.error or "") and "error_max_turns" in (result.error or "")

    async def broke(tools: dict[str, Any]) -> dict[str, Any]:
        await tools["submit_output"].handler({"answer": 3})
        return _final(subtype="error_max_budget_usd")

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(broke)).run(_task(), Executor())
    assert result.stop_reason == "budget"  # a budget stop stays a budget stop


def test_output_rules_are_checked_on_submit(tracker: CostTracker) -> None:
    rules = {"properties": {"answer": {"pattern": "^Long"}}}

    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        bad = await tools["submit_output"].handler({"answer": "Short"})
        assert bad["is_error"] and "does not match '^Long'" in bad["content"][0]["text"]
        await tools["submit_output"].handler({"answer": "LongBench"})
        return _final()

    sdk = FakeSdk(agent)
    result = ClaudeAgentSdkRuntime(tracker, sdk=sdk).run(_task(output_rules=rules), Executor())
    assert result.ok and result.output == {"answer": "LongBench"}


@pytest.mark.parametrize(
    ("subtype", "stop"),
    [
        ("error_max_turns", "max_turns"),
        ("error_max_budget_usd", "budget"),
        ("success", "invalid_output"),
    ],
)
def test_stop_reasons_without_a_submission(tracker: CostTracker, subtype: str, stop: str) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        return _final(subtype=subtype)

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), Executor())
    assert result.stop_reason == stop and not result.ok


def test_an_sdk_side_error_is_an_error_with_its_text(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        return _final(subtype="error_during_execution", is_error=True, errors=[LEAKY])

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), Executor())
    assert result.stop_reason == "error"
    assert "error_during_execution: connection refused" in (result.error or "")
    assert "abcd1234" not in (result.error or "")


def test_the_prompt_is_streamed_as_one_user_message(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        await tools["submit_output"].handler({"answer": "x"})
        return _final()

    sdk = FakeSdk(agent)
    assert ClaudeAgentSdkRuntime(tracker, sdk=sdk).run(_task(), Executor()).ok
    (message,) = sdk.sent
    assert message["type"] == "user" and message["message"]["role"] == "user"


def test_a_slow_tool_runs_off_the_event_loop(tracker: CostTracker) -> None:
    class Slow(Executor):
        def call(self, call: ToolCall) -> ToolResult:
            import threading

            self.thread = threading.current_thread()
            return super().call(call)

    executor = Slow()

    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        import threading

        executor.loop_thread = threading.current_thread()  # type: ignore[attr-defined]
        await tools["list_papers"].handler({})
        return _final()

    ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), executor)
    assert executor.thread is not executor.loop_thread  # type: ignore[attr-defined]


def test_no_budget_left_makes_no_call(tracker: CostTracker) -> None:
    sdk = FakeSdk(lambda tools: None)  # type: ignore[arg-type, return-value]
    result = ClaudeAgentSdkRuntime(tracker, sdk=sdk).run(
        _task(budget_remaining_usd=0.0), Executor()
    )
    assert result.stop_reason == "budget" and sdk.options is None


def test_a_failing_sdk_is_a_recorded_error(tracker: CostTracker) -> None:
    async def agent(tools: dict[str, Any]) -> dict[str, Any]:
        raise ConnectionError(LEAKY)

    result = ClaudeAgentSdkRuntime(tracker, sdk=FakeSdk(agent)).run(_task(), Executor())
    assert result.stop_reason == "error" and "sk-***" in (result.error or "")
    assert "abcd1234" not in (result.error or "") and "cost is unknown" in (result.error or "")
    (cost,) = tracker._store.read("costs")  # type: ignore[attr-defined]
    assert cost.runtime == "claude_agent_sdk" and cost.usd == 0.0 and cost.tokens_in == 0


def test_make_runtime_builds_it(tracker: CostTracker) -> None:
    runtime = make_runtime("claude_agent_sdk", tracker, sdk=FakeSdk(lambda tools: None))  # type: ignore[arg-type, return-value]
    assert isinstance(runtime, ClaudeAgentSdkRuntime) and runtime.model == "claude-haiku-4-5"
