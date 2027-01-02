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
