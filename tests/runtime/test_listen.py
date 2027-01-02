"""Reading a reply as it is written (#1088): the partial-field reader and the OpenAI stream."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from literate.core.store import ProjectStore
from literate.runtime.base import SUBMIT_TOOL, AgentTask, Message
from literate.runtime.cost import CostTracker
from literate.runtime.listen import current_listener, listening, partial_field
from literate.runtime.openai_adapter import OpenAIRuntime

SCHEMA = {
    "type": "object",
    "properties": {"reply": {"type": "string", "minLength": 1}},
    "required": ["reply"],
}


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ("", None),
        ('{"rep', None),
        ('{"reply": ', None),
        ('{"reply": "', ""),
        ('{"reply": "Two op', "Two op"),
        ('{"reply":"line\\nnext \\"q\\" \\\\ done"', 'line\nnext "q" \\ done'),
        ('{"reply": "ends in \\', "ends in "),  # a half-written escape is left out
        ('{"reply": "caf\\u00e9 \\u00', "café "),
        ('{"reply": "smile \\ud83d\\ude00!', "smile 😀!"),
        ('{"reply": "half a pair \\ud83d', "half a pair "),
        ('{"reply": "done", "action": null}', "done"),
        ('{"action": null, "reply": "second"}', "second"),
        ('{"reply": 3}', None),
    ],
)
def test_partial_field(arguments: str, expected: str | None) -> None:
    assert partial_field(arguments, "reply") == expected


def test_listening_sets_and_restores_the_listener() -> None:
    assert current_listener() is None
    with listening(lambda text: None, field="note"):
        listener = current_listener()
        assert listener is not None and listener.field == "note"
    assert current_listener() is None


def _chunk(
    *, args: str | None = None, name: str | None = None, finish: str | None = None
) -> SimpleNamespace:
    call = SimpleNamespace(
        index=0,
        id="call_1" if name else None,
        function=SimpleNamespace(name=name, arguments=args),
    )
    delta = SimpleNamespace(content=None, tool_calls=[call] if (args or name) else None)
    return SimpleNamespace(
        model="gpt-test",
        usage=None,
        choices=[SimpleNamespace(delta=delta, finish_reason=finish)],
    )


class StreamClient:
    """Answers a streamed call with chunks, a plain call with an assertion error."""

    def __init__(self, chunks: list[SimpleNamespace]) -> None:
        self.chunks = chunks
        self.requests: list[dict[str, Any]] = []
        self.chat = self

    @property
    def completions(self) -> StreamClient:
        return self

    def create(self, **params: Any) -> Any:
        self.requests.append(params)
        assert params.get("stream") is True, "a listener asks for a stream"
        return iter(self.chunks)


def _task() -> AgentTask:
    return AgentTask(
        system="Answer.",
        messages=[Message(role="user", content="hi")],
        output_schema=SCHEMA,
        max_turns=2,
        budget_remaining_usd=5.0,
        stage="chat",
    )


class Turn:
    """One model turn: tool calls ``(name, arguments)``, given streamed or whole."""

    def __init__(self, *calls: tuple[str, dict[str, Any]], tokens: tuple[int, int] = (100, 20)):
        self.calls = [(f"call_{i}", name, json.dumps(args)) for i, (name, args) in enumerate(calls)]
        self.tokens = tokens

    def whole(self) -> SimpleNamespace:
        tool_calls = [
            SimpleNamespace(id=i, type="function", function=SimpleNamespace(name=n, arguments=a))
            for i, n, a in self.calls
        ]
        message = SimpleNamespace(content=None, tool_calls=tool_calls)
        usage = SimpleNamespace(prompt_tokens=self.tokens[0], completion_tokens=self.tokens[1])
        choice = SimpleNamespace(message=message, finish_reason="tool_calls")
        return SimpleNamespace(model="gpt-test", usage=usage, choices=[choice])

    def chunks(self, *, cut: bool = False, finish: bool = True) -> list[SimpleNamespace]:
        out: list[SimpleNamespace] = []
        for index, (call_id, name, args) in enumerate(self.calls):
            head = SimpleNamespace(
                index=index, id=call_id, function=SimpleNamespace(name=name, arguments="")
            )
            out.append(_delta([head]))
            for k in range(0, len(args), 5):
                part = SimpleNamespace(
                    index=index,
                    id=None,
                    function=SimpleNamespace(name=None, arguments=args[k : k + 5]),
                )
                out.append(_delta([part]))
        if cut:
            return out[: len(out) // 2]
        if finish:
            out.append(
                SimpleNamespace(
                    model="gpt-test",
                    usage=None,
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content=None, tool_calls=None),
                            finish_reason="tool_calls",
                        )
                    ],
                )
            )
        usage = SimpleNamespace(prompt_tokens=self.tokens[0], completion_tokens=self.tokens[1])
        out.append(SimpleNamespace(model="gpt-test", usage=usage, choices=[]))
        return out


def _delta(parts: list[SimpleNamespace]) -> SimpleNamespace:
    delta = SimpleNamespace(content=None, tool_calls=parts)
    return SimpleNamespace(
        model="gpt-test", usage=None, choices=[SimpleNamespace(delta=delta, finish_reason=None)]
    )


class Client:
    """A scripted client: each entry answers one call. An entry is a ``Turn`` (given streamed or
    whole, as asked), an exception to raise at the call, or ``("break", Turn)`` for a stream that
    raises part-way, or ``("short", Turn)`` for one that stops without a finish."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.chat = self

    @property
    def completions(self) -> Client:
        return self

    def create(self, **params: Any) -> Any:
        self.requests.append(params)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            how, turn = item
            chunks = turn.chunks(cut=True) if how == "break" else turn.chunks(finish=False)

            def stream() -> Any:
                yield from chunks
                if how == "break":
                    raise ConnectionResetError("peer reset")

            return stream()
        return iter(item.chunks()) if params.get("stream") else item.whole()


class Tools:
    def call(self, call: Any) -> Any:
        from literate.runtime.base import ToolResult

        return ToolResult(call_id=call.id, name=call.name, output={"text": "The brief."})


def _runtime(tmp_path: Path, script: list[Any]) -> tuple[OpenAIRuntime, Client, CostTracker]:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    tracker = CostTracker(store, budget_usd=5.0)
    client = Client(script)
    return (
        OpenAIRuntime(tracker, client=client, model="gpt-4o-mini", sleep=lambda s: None),
        client,
        tracker,
    )


READ = ("read_brief", {})
SUBMIT = (SUBMIT_TOOL, {"reply": "Hello there, in full."})


def _tools_task() -> AgentTask:
    from literate.runtime.base import ToolSpec

    spec = ToolSpec(name="read_brief", description="Read", parameters={"type": "object"})
    return _task().model_copy(update={"tools": [spec], "max_turns": 4})


def test_streamed_and_unstreamed_runs_give_the_same_result(tmp_path: Path) -> None:
    """#1088 R1-6: output, usage and cost match, with a read tool call before the submission."""
    script = lambda: [Turn(READ, tokens=(50, 5)), Turn(SUBMIT)]  # noqa: E731
    plain, _, _ = _runtime(tmp_path / "a", script())
    whole = plain.run(_tools_task(), Tools())  # type: ignore[arg-type]
    streamed, client, _ = _runtime(tmp_path / "b", script())
    heard: list[str] = []
    with listening(heard.append):
        live = streamed.run(_tools_task(), Tools())  # type: ignore[arg-type]
    assert live.stop_reason == whole.stop_reason == "completed"
    assert live.output == whole.output and live.usage == whole.usage
    assert live.cost_usd == pytest.approx(whole.cost_usd) and live.cost_usd > 0
    assert [t.call.name for t in live.trace] == [t.call.name for t in whole.trace] == ["read_brief"]
    assert heard[-1] == "Hello there, in full." and all(r.get("stream") for r in client.requests)


@pytest.mark.parametrize("how", ["break", "short"])
def test_a_broken_or_cut_stream_is_retried_and_heard_again_from_the_start(
    tmp_path: Path, how: str
) -> None:
    runtime, client, _ = _runtime(tmp_path, [(how, Turn(SUBMIT)), Turn(SUBMIT)])
    heard: list[str] = []
    with listening(heard.append):
        result = runtime.run(_task(), Tools())  # type: ignore[arg-type]
    assert result.stop_reason == "completed" and result.output == SUBMIT[1]
    assert len(client.requests) == 2
    # the broken try was heard in part; the retry is heard again from its start, to the end
    assert heard[0] != heard[-1] and heard[-1] == "Hello there, in full."
    assert all(SUBMIT[1]["reply"].startswith(h) for h in heard)


def test_a_corrected_submission_is_heard_from_its_start(tmp_path: Path) -> None:
    strict = {**SCHEMA, "additionalProperties": False}
    bad = (SUBMIT_TOOL, {"reply": "A long first try that is wrong", "extra": 1})
    runtime, _, _ = _runtime(tmp_path, [Turn(bad), Turn((SUBMIT_TOOL, {"reply": "Fixed"}))])
    heard: list[str] = []
    with listening(heard.append):
        result = runtime.run(_task().model_copy(update={"output_schema": strict}), Tools())  # type: ignore[arg-type]
    assert result.stop_reason == "completed" and result.output == {"reply": "Fixed"}
    assert "A long first try that is wrong" in heard and heard[-1] == "Fixed"


def test_a_server_that_refuses_streaming_gets_the_call_unstreamed(tmp_path: Path) -> None:
    import httpx2
    import openai

    request = httpx2.Request("POST", "https://x.invalid")
    refused = openai.BadRequestError(
        "stream_options not supported", response=httpx2.Response(400, request=request), body=None
    )
    runtime, client, _ = _runtime(tmp_path, [refused, Turn(SUBMIT)])
    with listening(lambda text: None):
        result = runtime.run(_task(), Tools())  # type: ignore[arg-type]
    assert result.stop_reason == "completed"
    assert client.requests[0].get("stream") is True and "stream" not in client.requests[1]


def test_openai_streams_the_reply_to_the_listener_and_returns_the_same_result(
    tmp_path: Path,
) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    tracker = CostTracker(store, budget_usd=5.0)
    arguments = json.dumps({"reply": "Hello there"})
    pieces = [arguments[:12], arguments[12:16], arguments[16:]]
    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20)
    chunks = [
        _chunk(name=SUBMIT_TOOL, args=""),
        *(_chunk(args=p) for p in pieces),
        _chunk(finish="tool_calls"),
        SimpleNamespace(model="gpt-test", usage=usage, choices=[]),
    ]
    client = StreamClient(chunks)
    runtime = OpenAIRuntime(tracker, client=client, model="gpt-test")
    heard: list[str] = []
    with listening(heard.append):
        result = runtime.run(_task(), tools=SimpleNamespace(call=None))  # type: ignore[arg-type]
    assert result.stop_reason == "completed" and result.output == {"reply": "Hello there"}
    assert heard[-1] == "Hello there" and len(heard) >= 2
    assert all(heard[-1].startswith(h) for h in heard)  # it only grows
    assert client.requests[0]["stream_options"] == {"include_usage": True}
    assert result.usage.tokens_in == 100 and result.usage.tokens_out == 20  # from the stream


def test_openai_without_a_listener_does_not_stream(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    runtime = OpenAIRuntime(CostTracker(store, budget_usd=5.0), client=StreamClient([]))
    with pytest.raises(AssertionError, match="a listener asks for a stream"):
        runtime.run(_task(), tools=SimpleNamespace(call=None))  # type: ignore[arg-type]
