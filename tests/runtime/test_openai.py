"""The openai runtime adapter, driven by recorded responses and an in-memory client (issue #10)."""

from __future__ import annotations

import copy
import json
import socket
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from openai.types.chat import ChatCompletion

from literate.core.store import ProjectStore
from literate.runtime.base import (
    LAST_TURN,
    MAX_CORRECTIONS,
    AgentRuntime,
    AgentTask,
    Message,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from literate.runtime.cost import CostTracker
from literate.runtime.openai_adapter import (
    API_KEY_ENV,
    MODEL_ENV,
    NUDGE,
    SUBMIT_TOOL,
    OpenAIRuntime,
    RuntimeConfigError,
)

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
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


def text_response(content: str, finish_reason: str = "stop") -> dict[str, Any]:
    data = fixture("text_answer")
    data["choices"][0]["message"]["content"] = content
    data["choices"][0]["finish_reason"] = finish_reason
    return data


def tool_response(*calls: tuple[str, str, str]) -> dict[str, Any]:
    """A response with tool calls given as (id, name, raw arguments string)."""
    data = fixture("tool_call_read_brief")
    data["choices"][0]["message"]["tool_calls"] = [
        {"id": i, "type": "function", "function": {"name": n, "arguments": a}} for i, n, a in calls
    ]
    return data


def api_error(kind: str, status: int = 500) -> openai.APIError:
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx2.Response(status, request=request)
    if kind == "rate_limit":
        return openai.RateLimitError("rate limited", response=response, body=None)
    if kind == "connection":
        return openai.APIConnectionError(request=request)
    if kind == "timeout":
        return openai.APITimeoutError(request=request)
    if kind == "status":
        return openai.APIStatusError(f"status {status}", response=response, body=None)
    raise AssertionError(kind)


class FakeClient:
    """Stands in for ``openai.OpenAI``: returns scripted responses or raises scripted errors."""

    def __init__(self, script: list[dict[str, Any] | Exception]) -> None:
        self.script = [copy.deepcopy(s) if isinstance(s, dict) else s for s in script]
        self.requests: list[dict[str, Any]] = []
        self.chat = self

    @property
    def completions(self) -> FakeClient:
        return self

    def create(self, **params: Any) -> ChatCompletion:
        self.requests.append(copy.deepcopy(params))  # the adapter mutates its message list later
        if not self.script:
            raise AssertionError("the fake client ran out of scripted responses")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatCompletion.model_validate(item)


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

    def refuse(*args: object, **kwargs: object) -> None:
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
    tracker: CostTracker, script: list[dict[str, Any] | Exception], **kw: Any
) -> tuple[OpenAIRuntime, FakeClient]:
    client = FakeClient(script)
    sleeps: list[float] = []
    kw.setdefault("sleep", sleeps.append)
    rt = OpenAIRuntime(tracker, client=client, **kw)
    client.sleeps = sleeps  # type: ignore[attr-defined]
    return rt, client


def _task(**overrides: object) -> AgentTask:
    base: dict[str, object] = {
        "system": "You draft scoping questions.",
        "messages": [Message(role="user", content="Draft the questions.")],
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


# ---- construction --------------------------------------------------------------------------------


def test_is_a_runtime(tracker: CostTracker) -> None:
    rt, _ = runtime(tracker, [])
    assert isinstance(rt, AgentRuntime)
    assert rt.name == "openai"


def test_missing_api_key(tracker: CostTracker, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeConfigError, match=API_KEY_ENV):
        OpenAIRuntime(tracker)
    monkeypatch.setenv(API_KEY_ENV, "sk-test-not-real")
    built = OpenAIRuntime(tracker)  # builds a real client object; no call is made
    assert built.name == "openai"
    assert OpenAIRuntime(tracker, api_key="sk-arg").model == "gpt-4o-mini"


def test_model_selection(tracker: CostTracker, monkeypatch: pytest.MonkeyPatch) -> None:
    rt, client = runtime(tracker, [fixture("submit_output")])
    rt.run(_task(model="gpt-4.1-mini"), Tools())
    assert client.requests[0]["model"] == "gpt-4.1-mini"  # the task's hint wins
    monkeypatch.setenv(MODEL_ENV, "gpt-4.1")
    rt, client = runtime(tracker, [fixture("submit_output")])
    assert rt.model == "gpt-4.1"
    rt.run(_task(model=None), Tools())
    assert client.requests[0]["model"] == "gpt-4.1"  # then the env
    rt, _ = runtime(tracker, [], model="gpt-5-mini")
    assert rt.model == "gpt-5-mini"  # an explicit argument beats the env


# ---- the loop ------------------------------------------------------------------------------------


def test_tool_loop_and_submit_output(tracker: CostTracker, store: ProjectStore) -> None:
    rt, client = runtime(tracker, [fixture("tool_call_read_brief"), fixture("submit_output")])
    tools = Tools()
    result = rt.run(_task(), tools)
    assert result.ok
    assert result.output == {"questions": ["How are LLMs evaluated on long documents?"]}
    assert result.turns == 2
    assert result.model == "gpt-4o-mini-2024-07-18"  # the model the API reported
    assert [c.name for c in tools.calls] == ["read_brief"]
    assert tools.calls[0].arguments == {"version": 1}
    assert len(result.trace) == 1 and result.trace[0].result.output == {"text": "The brief."}

    first, second = client.requests
    assert first["messages"][0] == {"role": "system", "content": "You draft scoping questions."}
    assert first["messages"][1] == {"role": "user", "content": "Draft the questions."}
    assert first["max_completion_tokens"] == 4096
    assert first["seed"] == 7
    assert first["tool_choice"] == "auto"
    names = [t["function"]["name"] for t in first["tools"]]
    assert names == ["read_brief", SUBMIT_TOOL]
    assert first["tools"][1]["function"]["parameters"] == SCHEMA
    # the second request carries the assistant's tool call and the tool result back to the API
    assert second["messages"][2]["role"] == "assistant"
    assert second["messages"][2]["tool_calls"][0]["function"]["name"] == "read_brief"
    assert second["messages"][3] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": json.dumps({"text": "The brief."}),
    }


def test_usage_and_cost_are_recorded(tracker: CostTracker, store: ProjectStore) -> None:
    rt, _ = runtime(tracker, [fixture("tool_call_read_brief"), fixture("submit_output")])
    result = rt.run(_task(), Tools())
    costs = store.read("costs")
    assert [(c.tokens_in, c.tokens_out) for c in costs] == [(120, 14), (260, 31)]
    assert {c.model for c in costs} == {"gpt-4o-mini-2024-07-18"}
    assert {c.runtime for c in costs} == {"openai"}
    assert {c.stage for c in costs} == {"scoping"}
    assert {c.protocol_version for c in costs} == {1}
    assert len({c.prompt_hash for c in costs}) == 1
    assert (
        result.usage.tokens_in == 380 and result.usage.tokens_out == 45 and result.usage.calls == 2
    )
    assert result.cost_usd == pytest.approx(sum(c.usd for c in costs))
    assert all(c.price_source == "table" for c in costs)  # dated name resolves to gpt-4o-mini
    assert costs[0].usd == pytest.approx(tracker.cost_of("gpt-4o-mini", 120, 14))
    assert tracker.spent_usd == pytest.approx(result.cost_usd)


def test_text_output_without_schema(tracker: CostTracker) -> None:
    rt, client = runtime(tracker, [fixture("text_answer")])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.ok
    assert result.output == "Here is a summary of the brief."
    assert all(t["function"]["name"] != SUBMIT_TOOL for t in client.requests[0]["tools"])


def test_text_instead_of_submit_output(tracker: CostTracker) -> None:
    # one nudge, then the model complies
    rt, client = runtime(
        tracker, [text_response("I think these questions..."), fixture("submit_output")]
    )
    result = rt.run(_task(), Tools())
    assert result.ok and result.turns == 2
    assert client.requests[1]["messages"][-1] == {"role": "user", "content": NUDGE}
    # valid JSON text is accepted without a nudge
    rt, _ = runtime(tracker, [text_response(json.dumps({"questions": ["q"]}))])
    assert rt.run(_task(), Tools()).ok
    # text twice is invalid output, not a success
    rt, _ = runtime(tracker, [text_response("no"), text_response("still no")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "invalid_output"
    assert result.output == "still no"
    assert result.error is not None and SUBMIT_TOOL in result.error


def test_invalid_submit_output_gets_a_correction_turn(tracker: CostTracker) -> None:
    script = [tool_response(("c", SUBMIT_TOOL, '{"questions": []}')), fixture("submit_output")]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(), Tools())
    assert result.ok and result.turns == 2 and result.usage.calls == 2
    sent = client.requests[1]["messages"][-1]
    assert sent["role"] == "tool" and sent["tool_call_id"] == "c"
    assert "rejected:" in sent["content"] and "questions" in sent["content"]
    rejected = [t for t in result.trace if t.call.name == SUBMIT_TOOL]
    assert [t.call.id for t in rejected] == ["c"] and "rejected:" in str(rejected[0].result.error)


def test_invalid_submit_output_after_max_corrections(tracker: CostTracker) -> None:
    script = [
        tool_response((f"c{i}", SUBMIT_TOOL, '{"questions": []}'))
        for i in range(MAX_CORRECTIONS + 1)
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
    script = [tool_response((f"c{i}", SUBMIT_TOOL, '{"questions": []}')) for i in range(2)]
    rt, client = runtime(tracker, script)
    result = rt.run(_task().model_copy(update={"max_turns": 1}), Tools())
    assert result.turns == 1 and len(client.requests) == 1  # no call past max_turns
    # the last submission was rejected and never corrected: its reason is the error
    assert result.stop_reason == "invalid_output" and result.output == {"questions": []}
    assert result.error is not None and "questions" in result.error
    assert "not corrected within 1 turns" in result.error


def test_bad_tool_arguments(tracker: CostTracker) -> None:
    script = [
        tool_response(
            ("c1", "read_brief", "{not json"), ("c2", "explode", "{}"), ("c3", "nope", "[]")
        ),
        fixture("submit_output"),
    ]
    rt, client = runtime(tracker, script)
    tools = Tools()
    result = rt.run(_task(), tools)
    assert result.ok
    errors = {t.call.id: t.result.error for t in result.trace}
    assert "not valid JSON" in str(errors["c1"])
    assert errors["c2"] == "RuntimeError: tool crashed"
    assert "JSON object" in str(errors["c3"])
    assert [c.name for c in tools.calls] == [
        "explode"
    ]  # only the parsable call reached the executor
    tool_messages = [m for m in client.requests[1]["messages"] if m["role"] == "tool"]
    assert {m["tool_call_id"] for m in tool_messages} == {"c1", "c2", "c3"}
    assert all(json.loads(m["content"])["error"] for m in tool_messages)


def test_unsupported_tool_call_type_is_reported_but_not_echoed(tracker: CostTracker) -> None:
    data = fixture("tool_call_read_brief")
    data["choices"][0]["message"]["tool_calls"] = [
        {"id": "x1", "type": "custom", "custom": {"name": "weird", "input": "?"}},
    ]
    rt, client = runtime(tracker, [data, fixture("submit_output")])
    result = rt.run(_task(), Tools())
    assert result.ok
    assert (
        result.trace[0].result.error is not None and "unsupported" in result.trace[0].result.error
    )
    second = client.requests[1]["messages"]
    assert second[2] == {"role": "assistant", "content": ""}  # no empty tool_calls, content set
    assert all(m["role"] != "tool" for m in second)  # no orphan tool message for the API to reject


def test_truncated_response(tracker: CostTracker) -> None:
    rt, _ = runtime(tracker, [text_response("partial", finish_reason="length")])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error"
    assert "cut off" in str(result.error)
    assert result.turns == 1 and result.usage.calls == 1


def test_content_filter_and_empty_answer_are_not_success(tracker: CostTracker) -> None:
    rt, _ = runtime(tracker, [text_response("", finish_reason="content_filter")])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.stop_reason == "error"
    assert "content_filter" in str(result.error)
    rt, _ = runtime(tracker, [text_response("")])
    result = rt.run(_task(output_schema=None), Tools())
    assert result.stop_reason == "invalid_output"
    assert "empty" in str(result.error)
    data = text_response("")
    data["choices"][0]["message"]["content"] = None
    rt, _ = runtime(tracker, [data])
    assert rt.run(_task(output_schema=None), Tools()).stop_reason == "invalid_output"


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
    assert client.requests == []  # refused before any call
    assert store.read("costs") == []
    roomy = CostTracker(store, budget_usd=5.0)
    rt, client = runtime(roomy, [fixture("submit_output")])
    result = rt.run(_task(budget_remaining_usd=0.0001), Tools())
    assert result.stop_reason == "budget" and "its cap" in str(result.error)
    assert client.requests == []


# ---- retries -------------------------------------------------------------------------------------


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
    assert result.usage.calls == 1  # failed attempts are not usage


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


def test_a_key_echoed_in_an_error_is_redacted(tracker: CostTracker) -> None:
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    error = openai.AuthenticationError(
        "Error code: 401 - Incorrect API key provided: sk-proj-abcd1234*********************xyz9.",
        response=httpx2.Response(401, request=request),
        body=None,
    )
    rt, _ = runtime(tracker, [error])
    result = rt.run(_task(), Tools())
    assert result.stop_reason == "error"
    assert "sk-***" in str(result.error) and "abcd1234" not in str(result.error)
    assert "xyz9" not in str(result.error)


RULES = {"properties": {"questions": {"items": {"pattern": "[?]$"}}}}


def test_output_rules_are_checked_but_never_sent(tracker: CostTracker) -> None:
    script = [tool_response(("c", SUBMIT_TOOL, '{"questions": ["Why"]}')), fixture("submit_output")]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(output_rules=RULES), Tools())
    assert client.requests[0]["tools"][1]["function"]["parameters"] == SCHEMA
    assert "pattern" not in json.dumps(client.requests)  # the rules never reach the API
    rejected = [t for t in result.trace if t.call.name == SUBMIT_TOOL]
    assert len(rejected) == 1 and "does not match '[?]$'" in str(rejected[0].result.error)
    assert result.ok and result.turns == 2


def test_the_last_turn_is_announced(tracker: CostTracker) -> None:
    script = [
        tool_response(("c", "read_brief", "{}")),
        tool_response(("c", "read_brief", "{}")),
        fixture("submit_output"),
    ]
    rt, client = runtime(tracker, script)
    result = rt.run(_task(max_turns=3), Tools())
    assert result.ok and result.turns == 3
    last = client.requests[2]["messages"][-1]
    assert last == {"role": "user", "content": LAST_TURN}
    assert all(LAST_TURN not in json.dumps(r) for r in client.requests[:2])


def test_no_notice_for_a_single_turn(tracker: CostTracker) -> None:
    rt, client = runtime(tracker, [fixture("submit_output")])
    assert rt.run(_task(max_turns=1), Tools()).ok
    assert LAST_TURN not in json.dumps(client.requests)


def test_the_last_turn_estimate_includes_the_notice(
    tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    import literate.runtime.openai_adapter as adapter

    estimated: list[list[Any]] = []
    real = adapter.task_text

    def spy(task: AgentTask, messages: list[Any]) -> str:
        estimated.append(list(messages))
        return real(task, messages)

    monkeypatch.setattr(adapter, "task_text", spy)
    rt, _ = runtime(tracker, [tool_response(("c", "read_brief", "{}")), fixture("submit_output")])
    assert rt.run(_task(max_turns=2), Tools()).ok
    assert estimated[-1][-1].content == LAST_TURN
    assert all(m.content != LAST_TURN for m in estimated[0])


def test_the_name_asked_for_is_recorded_beside_the_model_that_answered(
    tracker: CostTracker, store: ProjectStore
) -> None:
    # H13-12: the provider answers with a dated model; both names go into the cost log
    rt, client = runtime(tracker, [fixture("submit_output")], model="gpt-4o-mini")
    assert rt.run(_task(), Tools()).stop_reason == "completed"
    [record] = store.read("costs")
    assert client.requests[0]["model"] == "gpt-4o-mini"
    assert record.requested_model == "gpt-4o-mini"
    assert record.model == "gpt-4o-mini-2024-07-18"  # what the response says it ran


def test_a_response_that_names_no_model_records_no_requested_name(
    tracker: CostTracker, store: ProjectStore
) -> None:
    # some compatible servers leave the model out: the name recorded as the model is then the
    # request's own, and recording it as requested too would make a later dated answer a "move"
    rt, _ = runtime(tracker, [fixture("submit_output", model="")], model="some-model")
    assert rt.run(_task(), Tools()).stop_reason == "completed"
    [record] = store.read("costs")
    assert (record.model, record.requested_model) == ("some-model", None)
