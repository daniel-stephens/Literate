"""The anthropic runtime adapter, driven by hand-written Message fixtures (issue #50).

The JSON under ``fixtures/anthropic/`` follows the SDK schema. Nothing was captured from
the live API: there is no ``ANTHROPIC_API_KEY``. Replace the files with real responses
when a key exists.
"""

from __future__ import annotations

import copy
import json
import socket
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types import Message

from literate.core.store import ProjectStore
from literate.runtime.anthropic_adapter import (
    API_KEY_ENV,
    MODEL_ENV,
    NUDGE,
    SUBMIT_TOOL,
    AnthropicRuntime,
    RuntimeConfigError,
)
from literate.runtime.base import (
    LAST_TURN,
    MAX_CORRECTIONS,
    AgentRuntime,
    AgentTask,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from literate.runtime.base import (
    Message as Turn,
)
from literate.runtime.cost import CostTracker

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
    "required": ["questions"],
}


def fixture(name: str, **changes: Any) -> dict[str, Any]:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    for key, value in changes.items():
        data[key] = value
    return data


def text_response(content: str, stop_reason: str = "end_turn") -> dict[str, Any]:
    data = fixture("text_answer")
    data["content"] = [{"type": "text", "text": content}]
    data["stop_reason"] = stop_reason
    return data


def tool_response(*calls: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
    """A response with tool_use blocks given as (id, name, input object)."""
    data = fixture("tool_call_read_brief")
    data["content"] = [{"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in calls]
    return data


def api_error(kind: str, status: int = 500) -> anthropic.APIError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    if kind == "rate_limit":
        return anthropic.RateLimitError("rate limited", response=response, body=None)
    if kind == "connection":
        return anthropic.APIConnectionError(request=request)
    if kind == "timeout":
        return anthropic.APITimeoutError(request)
    if kind == "status":
        return anthropic.APIStatusError(f"status {status}", response=response, body=None)
    raise AssertionError(kind)


class _Block:
    """A content block the SDK would reject, so a test can hand the adapter a bad ``input``."""

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)

    def model_dump(self, **_kwargs: Any) -> dict[str, Any]:
        return {key: value for key, value in self.__dict__.items() if value is not None}


class _Usage:
    input_tokens = 10
    output_tokens = 2
    cache_creation_input_tokens = None
    cache_read_input_tokens = None


class _Raw:
    def __init__(self, content: list[Any], stop_reason: str = "tool_use") -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.model = "claude-haiku-4-5-20251001"
        self.usage: _Usage | None = _Usage()


class FakeClient:
    """Stands in for ``anthropic.Anthropic``: scripted responses or scripted errors."""

    def __init__(self, script: list[Any]) -> None:
        self.script = [copy.deepcopy(s) if isinstance(s, dict) else s for s in script]
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **params: Any) -> Any:
        self.requests.append(copy.deepcopy(params))
        if not self.script:
            raise AssertionError("the fake client ran out of scripted responses")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, dict):
            return Message.model_validate(item)
        return item


class Tools:
    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    def call(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        if call.name == "read_brief":
            return ToolResult(call_id=call.id, name=call.name, output={"text": "The brief."})
        if call.name == "explode":
            raise RuntimeError("tool crashed")
        return ToolResult(call_id=call.id, name=call.name, error=f"unknown tool {call.name}")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    monkeypatch.delenv(MODEL_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here runs with sockets disabled: the adapter must never reach the API."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


@pytest.fixture
def tracker(store: ProjectStore) -> CostTracker:
    return CostTracker(store, budget_usd=5.0)


def runtime(
    tracker: CostTracker, script: list[Any], **kw: Any
) -> tuple[AnthropicRuntime, FakeClient]:
    client = FakeClient(script)
    sleeps: list[float] = []
    kw.setdefault("sleep", sleeps.append)
    rt = AnthropicRuntime(tracker, client=client, **kw)
    client.sleeps = sleeps  # type: ignore[attr-defined]
    return rt, client


def _task(**overrides: object) -> AgentTask:
    base: dict[str, object] = {
        "system": "You draft scoping questions.",
        "messages": [Turn(role="user", content="Draft the questions.")],
        "tools": [
            ToolSpec(
                name="read_brief",
                description="Read the brief",
                parameters={"type": "object", "properties": {"version": {"type": "integer"}}},
            )
        ],
        "output_schema": SCHEMA,
        "max_turns": 4,
        "budget_remaining_usd": 5.0,
        "stage": "scoping",
        "protocol_version": 1,
        "seed": 7,
    }
    return AgentTask.model_validate({**base, **overrides})


def test_is_a_runtime(tracker: CostTracker) -> None:
    rt, _ = runtime(tracker, [])
    assert isinstance(rt, AgentRuntime)
    assert rt.name == "anthropic"


def test_missing_api_key(tracker: CostTracker, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeConfigError, match=API_KEY_ENV):
        AnthropicRuntime(tracker)
    monkeypatch.setenv(API_KEY_ENV, "sk-ant-test-not-real")
    built = AnthropicRuntime(tracker)  # builds a real client object; no call is made
    assert built.name == "anthropic"
    assert AnthropicRuntime(tracker, api_key="sk-ant-arg").model == "claude-haiku-4-5"


def test_model_selection(tracker: CostTracker, monkeypatch: pytest.MonkeyPatch) -> None:
    rt, client = runtime(tracker, [fixture("submit_output")])
    rt.run(_task(model="claude-sonnet-4-6"), Tools())
    assert client.requests[0]["model"] == "claude-sonnet-4-6"
    monkeypatch.setenv(MODEL_ENV, "claude-sonnet-5")
    rt, client = runtime(tracker, [fixture("submit_output")])
    assert rt.model == "claude-sonnet-5"
    rt.run(_task(model=None), Tools())
    assert client.requests[0]["model"] == "claude-sonnet-5"
    rt, _ = runtime(tracker, [], model="claude-haiku-5-5")
    assert rt.model == "claude-haiku-5-5"


def test_tool_loop_and_submit_output(tracker: CostTracker) -> None:
    rt, client = runtime(tracker, [fixture("tool_call_read_brief"), fixture("submit_output")])
    tools = Tools()
    result = rt.run(_task(), tools)
    assert result.ok
    assert result.output == {"questions": ["How are LLMs evaluated on long documents?"]}
    assert result.turns == 2
    assert result.model == "claude-haiku-4-5-20251001"
    assert [c.name for c in tools.calls] == ["read_brief"]
    assert tools.calls[0].arguments == {"version": 1}
    assert len(result.trace) == 1 and result.trace[0].result.output == {"text": "The brief."}

    first, second = client.requests
    assert first["system"] == "You draft scoping questions."
    assert first["messages"] == [{"role": "user", "content": "Draft the questions."}]
    assert first["max_tokens"] == 4096
    assert "seed" not in first  # the Messages API has no seed
    assert first["tool_choice"] == {"type": "auto"}
    assert [t["name"] for t in first["tools"]] == ["read_brief", SUBMIT_TOOL]
    assert first["tools"][1]["input_schema"] == SCHEMA
    assert second["messages"][1]["content"][0]["name"] == "read_brief"
    assert second["messages"][2] == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_1",
                "content": json.dumps({"text": "The brief."}),
                "is_error": False,
            }
        ],
    }


def test_usage_and_cost_are_recorded(tracker: CostTracker, store: ProjectStore) -> None:
    rt, _ = runtime(tracker, [fixture("tool_call_read_brief"), fixture("submit_output")])
    result = rt.run(_task(), Tools())
    costs = store.read("costs")
    # 100 input + 15 cache-read + 2*5 cache-write, then 260 input
    assert [(c.tokens_in, c.tokens_out) for c in costs] == [(125, 14), (260, 31)]
    assert {c.model for c in costs} == {"claude-haiku-4-5-20251001"}
    assert {c.runtime for c in costs} == {"anthropic"}
    assert {c.stage for c in costs} == {"scoping"}
    assert {c.protocol_version for c in costs} == {1}
    assert len({c.prompt_hash for c in costs}) == 1
    assert (
        result.usage.tokens_in == 385 and result.usage.tokens_out == 45 and result.usage.calls == 2
    )
    assert result.cost_usd == pytest.approx(sum(c.usd for c in costs))
    assert all(c.price_source == "table" for c in costs)
    assert costs[0].usd == pytest.approx(tracker.cost_of("claude-haiku-4-5", 125, 14))
    assert tracker.spent_usd == pytest.approx(result.cost_usd)


def test_text_output_without_schema(tracker: CostTracker) -> None:
    rt, client = runtime(tracker, [fixture("text_answer")])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.ok
    assert result.output == "Here is a summary of the brief."
    assert all(t["name"] != SUBMIT_TOOL for t in client.requests[0]["tools"])


def test_text_instead_of_submit_output(tracker: CostTracker) -> None:
    rt, client = runtime(
        tracker, [text_response("I think these questions..."), fixture("submit_output")]
    )
    result = rt.run(_task(), Tools())
    assert result.ok and result.turns == 2
    assert client.requests[1]["messages"][-1] == {"role": "user", "content": NUDGE}
    rt, _ = runtime(tracker, [text_response(json.dumps({"questions": ["q"]}))])
    assert rt.run(_task(), Tools()).ok
    rt, _ = runtime(tracker, [text_response("no"), text_response("still no")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "invalid_output"
    assert result.output == "still no"
    assert result.error is not None and SUBMIT_TOOL in result.error


def test_invalid_submit_output_gets_a_correction_turn(tracker: CostTracker) -> None:
    script = [tool_response(("c", SUBMIT_TOOL, {"questions": []})), fixture("submit_output")]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(), Tools())
    assert result.ok and result.turns == 2 and result.usage.calls == 2
    block = client.requests[1]["messages"][-1]["content"][0]
    assert block["type"] == "tool_result" and block["tool_use_id"] == "c"
    assert block["is_error"] is True and "rejected:" in str(block["content"])
    rejected = [t for t in result.trace if t.call.name == SUBMIT_TOOL]
    assert [t.call.id for t in rejected] == ["c"] and "rejected:" in str(rejected[0].result.error)


def test_invalid_submit_output_after_max_corrections(tracker: CostTracker) -> None:
    script = [
        tool_response((f"c{i}", SUBMIT_TOOL, {"questions": []})) for i in range(MAX_CORRECTIONS + 1)
    ]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "invalid_output"
    assert result.output == {"questions": []}
    assert result.error is not None and "questions" in result.error
    assert result.turns == MAX_CORRECTIONS + 1 == len(client.requests)
    assert result.usage.calls == MAX_CORRECTIONS + 1
    assert result.cost_usd == pytest.approx(tracker.spent_usd)


def test_correction_turns_stop_at_max_turns(tracker: CostTracker) -> None:
    script = [tool_response((f"c{i}", SUBMIT_TOOL, {"questions": []})) for i in range(2)]
    rt, client = runtime(tracker, script)
    result = rt.run(_task().model_copy(update={"max_turns": 1}), Tools())
    assert result.turns == 1 and len(client.requests) == 1  # no call past max_turns
    # the last submission was rejected and never corrected: its reason is the error
    assert result.stop_reason == "invalid_output" and result.output == {"questions": []}
    assert result.error is not None and "questions" in result.error
    assert "not corrected within 1 turns" in result.error


def test_rejected_submission_keeps_tool_result_order(tracker: CostTracker) -> None:
    script = [
        tool_response(
            ("a", "read_brief", {}), ("s", SUBMIT_TOOL, {"questions": []}), ("b", "read_brief", {})
        ),
        fixture("submit_output"),
    ]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(), Tools())
    assert result.ok
    blocks = client.requests[1]["messages"][-1]["content"]
    assert [b["tool_use_id"] for b in blocks] == ["a", "s", "b"]
    assert blocks[1]["is_error"] is True and "rejected:" in str(blocks[1]["content"])


def test_bad_tool_arguments(tracker: CostTracker) -> None:
    raw = _Raw(
        [
            _Block(type="tool_use", id="c1", name="read_brief", input=["nope"]),
            _Block(type="tool_use", id="c2", name="explode", input={}),
            _Block(type="tool_use", id="c3", name="", input={}),
        ]
    )
    rt, client = runtime(tracker, [raw, fixture("submit_output")])
    tools = Tools()
    result = rt.run(_task(), tools)
    assert result.ok
    errors = {t.call.id: t.result.error for t in result.trace}
    assert "JSON object" in str(errors["c1"])
    assert errors["c2"] == "RuntimeError: tool crashed"
    assert "no name" in str(errors["c3"])
    assert [c.name for c in tools.calls] == ["explode"]
    blocks = client.requests[1]["messages"][-1]["content"]
    assert [b["tool_use_id"] for b in blocks] == ["c1", "c2", "c3"]
    assert all(b["is_error"] for b in blocks)


def test_tool_call_without_id_is_an_error(tracker: CostTracker) -> None:
    raw = _Raw([_Block(type="tool_use", id="", name="read_brief", input={})])
    rt, client = runtime(tracker, [raw, fixture("submit_output")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error" and "no id" in str(result.error)
    assert len(client.requests) == 1  # not sent back; the API could not match a tool_result


def test_thinking_blocks_are_echoed(tracker: CostTracker) -> None:
    data = fixture("tool_call_read_brief")
    data["content"] = [
        {"type": "thinking", "thinking": "check the brief", "signature": "sig"},
        *data["content"],
    ]
    rt, client = runtime(tracker, [data, fixture("submit_output")])
    assert rt.run(_task(), Tools()).ok
    echoed = client.requests[1]["messages"][1]["content"]
    assert echoed[0] == {"type": "thinking", "thinking": "check the brief", "signature": "sig"}


def test_prior_tool_messages_become_one_user_turn(tracker: CostTracker) -> None:
    prior = [
        Turn(role="user", content="Look."),
        Turn(
            role="assistant",
            tool_calls=[ToolCall(id="toolu_0", name="read_brief", arguments={"version": 1})],
        ),
        Turn(
            role="tool",
            tool_result=ToolResult(call_id="toolu_0", name="read_brief", output={"text": "x"}),
        ),
    ]
    rt, client = runtime(tracker, [fixture("submit_output")])
    assert rt.run(_task(messages=prior), Tools()).ok
    sent = client.requests[0]["messages"]
    assert sent[0] == {"role": "user", "content": "Look."}
    assert sent[1]["content"][0]["type"] == "tool_use"
    assert sent[2]["content"][0]["tool_use_id"] == "toolu_0"


def test_truncated_and_refusal(tracker: CostTracker, store: ProjectStore) -> None:
    rt, _ = runtime(tracker, [text_response("partial", stop_reason="max_tokens")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error" and "cut off" in str(result.error)
    assert result.turns == 1 and result.usage.calls == 1
    rt, _ = runtime(tracker, [text_response("", stop_reason="refusal")])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.stop_reason == "error" and "refusal" in str(result.error)
    rt, _ = runtime(tracker, [text_response("x", stop_reason="model_context_window_exceeded")])
    assert "context window" in str(rt.run(_task(), Tools()).error)
    rt, _ = runtime(tracker, [text_response("x", stop_reason="pause_turn")])
    assert rt.run(_task(), Tools()).stop_reason == "error"
    data = fixture("text_answer")
    data["content"] = [
        {"type": "server_tool_use", "id": "srv_1", "name": "web_search", "input": {"query": "x"}}
    ]
    rt, _ = runtime(tracker, [data])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error" and "unsupported" in str(result.error)
    missing = _Raw([_Block(type="text", text="hi")], stop_reason="end_turn")
    missing.usage = None
    before = len(store.read("costs"))
    rt, _ = runtime(tracker, [missing])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.stop_reason == "error" and "usage" in str(result.error)
    assert len(store.read("costs")) == before


def test_empty_answer_is_not_success(tracker: CostTracker) -> None:
    rt, _ = runtime(tracker, [text_response("")])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.stop_reason == "invalid_output"
    assert "empty" in str(result.error)
    data = fixture("text_answer")
    data["content"] = []
    rt, _ = runtime(tracker, [data])
    assert "no content" in str(rt.run(_task(output_schema=None), Tools()).error)


def test_max_turns(tracker: CostTracker) -> None:
    rt, _ = runtime(tracker, [fixture("tool_call_read_brief")] * 3)
    result = rt.run(_task(max_turns=2), Tools())
    assert result.stop_reason == "max_turns"
    assert result.turns == 2 and len(result.trace) == 2


def test_budget_before_call(store: ProjectStore) -> None:
    tight = CostTracker(store, budget_usd=0.0001)
    rt, client = runtime(tight, [fixture("submit_output")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "budget"
    assert client.requests == []
    assert store.read("costs") == []
    roomy = CostTracker(store, budget_usd=5.0)
    rt, client = runtime(roomy, [fixture("submit_output")])
    result = rt.run(_task(budget_remaining_usd=0.0001), Tools())
    assert result.stop_reason == "budget" and "its cap" in str(result.error)
    assert client.requests == []


def test_retries_with_backoff(tracker: CostTracker) -> None:
    script = [
        api_error("rate_limit"),
        api_error("connection"),
        api_error("timeout"),
        api_error("status", 503),
        fixture("submit_output"),
    ]
    rt, client = runtime(tracker, script, max_retries=4, backoff_seconds=0.5)
    result = rt.run(_task(), Tools())
    assert result.ok
    assert len(client.requests) == 5
    assert client.sleeps == [0.5, 1.0, 2.0, 4.0]  # type: ignore[attr-defined]
    assert result.usage.calls == 1


def test_client_error_is_not_retried(tracker: CostTracker) -> None:
    rt, client = runtime(tracker, [api_error("status", 400), fixture("submit_output")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error"
    assert "APIStatusError" in str(result.error)
    assert len(client.requests) == 1
    assert client.sleeps == []  # type: ignore[attr-defined]
    assert result.turns == 0


def test_retries_exhausted(tracker: CostTracker, store: ProjectStore) -> None:
    rt, client = runtime(tracker, [api_error("rate_limit")] * 3, max_retries=2)
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error"
    assert "RateLimitError" in str(result.error)
    assert len(client.requests) == 3
    assert store.read("costs") == []


def test_no_network() -> None:
    """The module-wide guard is active: a real connection attempt fails loudly."""
    with pytest.raises(AssertionError, match="network access attempted"):
        socket.create_connection(("127.0.0.1", 9), timeout=0.01)


RULES = {"properties": {"questions": {"items": {"pattern": "[?]$"}}}}


def test_output_rules_are_checked_but_never_sent(tracker: CostTracker) -> None:
    script = [tool_response(("c", SUBMIT_TOOL, {"questions": ["Why"]})), fixture("submit_output")]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(output_rules=RULES), Tools())
    assert client.requests[0]["tools"][1]["input_schema"] == SCHEMA
    assert "pattern" not in json.dumps(client.requests)  # the rules never reach the API
    rejected = [t for t in result.trace if t.call.name == SUBMIT_TOOL]
    assert len(rejected) == 1 and "does not match '[?]$'" in str(rejected[0].result.error)
    assert result.ok and result.turns == 2


def test_the_last_turn_is_announced(tracker: CostTracker) -> None:
    script = [
        tool_response(("c", "read_brief", {})),
        tool_response(("c", "read_brief", {})),
        fixture("submit_output"),
    ]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(max_turns=3), Tools())
    assert result.ok and result.turns == 3
    last = client.requests[2]["messages"][-1]
    assert last["role"] == "user" and last["content"][-1] == {"type": "text", "text": LAST_TURN}
    assert last["content"][0]["type"] == "tool_result"  # one user turn: roles still alternate
    assert all(LAST_TURN not in json.dumps(r) for r in client.requests[:2])


def test_no_notice_for_a_single_turn(tracker: CostTracker) -> None:
    rt, client = runtime(tracker, [fixture("submit_output")])
    assert rt.run(_task(max_turns=1), Tools()).ok
    assert LAST_TURN not in json.dumps(client.requests)


def test_the_last_turn_estimate_includes_the_notice(
    tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    import literate.runtime.anthropic_adapter as adapter

    estimated: list[list[Any]] = []
    real = adapter.task_text

    def spy(task: AgentTask, messages: list[Any]) -> str:
        estimated.append(list(messages))
        return real(task, messages)

    monkeypatch.setattr(adapter, "task_text", spy)
    rt, _ = runtime(tracker, [tool_response(("c", "read_brief", {})), fixture("submit_output")])
    assert rt.run(_task(max_turns=2), Tools()).ok
    assert estimated[-1][-1].content == LAST_TURN
    assert all(m.content != LAST_TURN for m in estimated[0])


def test_the_name_asked_for_is_recorded_beside_the_model_that_answered(
    tracker: CostTracker, store: ProjectStore
) -> None:
    # H13-12: the provider answers with a dated model; both names go into the cost log
    rt, client = runtime(tracker, [fixture("submit_output")], model="claude-haiku-4-5")
    assert rt.run(_task(), Tools()).stop_reason == "completed"
    [record] = store.read("costs")
    assert client.requests[0]["model"] == "claude-haiku-4-5"
    assert record.requested_model == "claude-haiku-4-5"
    assert record.model == "claude-haiku-4-5-20251001"  # what the response says it ran


def test_a_response_that_names_no_model_records_no_requested_name(
    tracker: CostTracker, store: ProjectStore
) -> None:
    # some compatible servers leave the model out: the name recorded as the model is then the
    # request's own, and recording it as requested too would make a later dated answer a "move"
    rt, _ = runtime(tracker, [fixture("submit_output", model="")], model="some-model")
    assert rt.run(_task(), Tools()).stop_reason == "completed"
    [record] = store.read("costs")
    assert (record.model, record.requested_model) == ("some-model", None)
