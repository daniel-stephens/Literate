"""Tool registry and the per-checkpoint executor (issue #12, H0-6a)."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from literate.core.store import ProjectStore
from literate.runtime.base import (
    AgentTask,
    ToolCall,
    ToolExecutor,
    ToolResult,
    ToolSpec,
)
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.tools.registry import (
    MAX_ERROR_CHARS,
    NO_ARGUMENTS,
    RESERVED_NAMES,
    TOOL_CALL_EVENT,
    RegistryError,
    StageTools,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
)

ECHO_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "times": {"type": "integer", "minimum": 1}},
    "required": ["text"],
    "additionalProperties": False,
}


def echo(context: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "echo": arguments["text"] * arguments.get("times", 1),
        "checkpoint": context.checkpoint,
        "protocol_version": context.protocol_version,
        "slug": context.store.slug,
    }


def boom(context: ToolContext, arguments: dict[str, Any]) -> Any:
    raise ToolError("the brief has no versions yet")


def crash(context: ToolContext, arguments: dict[str, Any]) -> Any:
    raise KeyError("missing")


def not_json(context: ToolContext, arguments: dict[str, Any]) -> Any:
    return {"when": object()}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    # registered under allowlisted names so the executor can reach them
    reg.register(Tool(name="read_brief", description="echo", parameters=ECHO_SCHEMA, fn=echo))
    reg.register(Tool(name="read_protocol", description="fails expectedly", fn=boom))
    reg.register(Tool(name="list_papers", description="crashes", fn=crash))
    reg.register(Tool(name="read_paper_pages", description="returns non-JSON", fn=not_json))
    reg.register(Tool(name="record_decision", description="filter only", fn=echo))
    reg.register(Tool(name="unlisted_tool", description="on no allowlist", fn=echo))
    return reg


def context(store: ProjectStore, checkpoint: str = "scoping", **kw: Any) -> ToolContext:
    return ToolContext(store=store, checkpoint=checkpoint, protocol_version=2, **kw)


# ---- registry -----------------------------------------------------------------------------------


def test_register_and_spec() -> None:
    reg = ToolRegistry()
    tool = reg.register(
        Tool(name="read_brief", description="Read it", parameters=ECHO_SCHEMA, fn=echo)
    )
    assert tool.name == "read_brief"
    assert reg.spec("read_brief") == ToolSpec(
        name="read_brief", description="Read it", parameters=ECHO_SCHEMA
    )
    assert "read_brief" in reg and "other" not in reg
    assert reg.names() == ["read_brief"] and len(reg) == 1
    assert reg.get("read_brief") is tool
    # default schema: an object with no properties, and none allowed
    plain = Tool(name="list_papers", description="List", fn=echo)
    assert plain.spec.parameters == NO_ARGUMENTS
    assert plain.validate_arguments({}) is None
    assert plain.validate_arguments({"x": 1}) is not None
    # the function is not part of the serialised tool
    assert "fn" not in tool.model_dump()

    # decorator form
    @reg.tool("read_protocol", "Read the protocol")
    def read_protocol(ctx: ToolContext, args: dict[str, Any]) -> str:
        return "protocol"

    assert reg.get("read_protocol").fn is read_protocol
    assert reg.get("read_protocol").parameters == NO_ARGUMENTS
    added = reg.add("list_papers", "List", echo, ECHO_SCHEMA)
    assert reg.get("list_papers") is added and added.parameters == ECHO_SCHEMA
    with pytest.raises(RegistryError, match="no tool named"):
        reg.get("missing")
    with pytest.raises(RegistryError, match="no tool named"):
        reg.spec("missing")


def test_reserved_and_duplicate_names() -> None:
    reg = ToolRegistry()
    assert {"approve", "send_back", "submit_output"} == RESERVED_NAMES
    for name in RESERVED_NAMES:
        with pytest.raises(ValueError, match="reserved"):
            Tool(name=name, description="never", fn=echo)
    reg.register(Tool(name="read_brief", description="once", fn=echo))
    with pytest.raises(RegistryError, match="already registered"):
        reg.register(Tool(name="read_brief", description="twice", fn=echo))
    # the registry's own constructors report every refusal as RegistryError
    with pytest.raises(RegistryError, match="already registered"):
        reg.add("read_brief", "thrice", echo)
    with pytest.raises(RegistryError, match="reserved"):
        reg.add("approve", "never", echo)
    with pytest.raises(RegistryError, match="invalid JSON schema"):
        reg.tool("t", "d", {"type": "nonsense"})(echo)
    with pytest.raises(RegistryError, match="pattern"):
        reg.add("Bad Name", "d", echo)
    assert reg.names() == ["read_brief"]
    with pytest.raises(RegistryError, match="already registered"):
        ToolRegistry(
            [Tool(name="a", description="x", fn=echo), Tool(name="a", description="y", fn=echo)]
        )
    for bad in ("", "Read_Brief", "read brief", "1tool", "read-brief"):
        with pytest.raises(ValueError):
            Tool(name=bad, description="bad name", fn=echo)
    with pytest.raises(ValueError):
        Tool(name="ok", description="", fn=echo)


def test_invalid_schema_is_rejected() -> None:
    with pytest.raises(ValueError, match="invalid JSON schema"):
        Tool(name="t", description="d", parameters={"type": "object", "properties": 7}, fn=echo)
    with pytest.raises(ValueError, match="invalid JSON schema"):
        Tool(name="t", description="d", parameters={"type": "nonsense"}, fn=echo)
    with pytest.raises(ValueError, match="must describe an object"):
        Tool(name="t", description="d", parameters={"type": "string"}, fn=echo)


# ---- executor -----------------------------------------------------------------------------------


def test_stage_tools_is_an_executor(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    assert isinstance(tools, ToolExecutor)
    assert tools.checkpoint == "scoping"
    with pytest.raises(ValueError, match="no tool allowlist"):
        StageTools(registry, context(store, "done"))


def test_specs_follow_the_allowlist(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    # every allowlisted name, registered or not, sorted
    assert tools.allowed == sorted(
        [
            "read_brief",
            "read_protocol",
            "list_papers",
            "read_paper_pages",
            "search_paper_text",
            "write_draft",
        ]
    )
    # only the registered ones are offered to the model, in the same order
    assert tools.available() == ["list_papers", "read_brief", "read_paper_pages", "read_protocol"]
    assert [s.name for s in tools.specs()] == tools.available()
    assert tools.specs()[1] == registry.spec("read_brief")
    # a tool on no allowlist is offered to nobody; a filter tool is not offered at scoping
    assert "unlisted_tool" not in tools.available()
    assert "record_decision" not in tools.available()
    assert "record_decision" in StageTools(registry, context(store, "filter")).available()
    # a checkpoint with an empty allowlist offers nothing
    assert StageTools(registry, context(store, "project")).specs() == []


def test_call_runs_the_tool(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    result = tools.call(ToolCall(id="c1", name="read_brief", arguments={"text": "ab", "times": 2}))
    assert result == ToolResult(
        call_id="c1",
        name="read_brief",
        output={"echo": "abab", "checkpoint": "scoping", "protocol_version": 2, "slug": "demo"},
    )
    assert result.error is None


def test_disallowed_tool(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    for name in ("record_decision", "unlisted_tool"):  # registered, but not for scoping
        result = tools.call(ToolCall(id="c1", name=name, arguments={"text": "x"}))
        assert result.output is None
        assert result.error is not None
        assert "not available at checkpoint 'scoping'" in result.error
        assert "read_brief" in result.error  # tells the agent what it may use
    empty = StageTools(registry, context(store, "project"))
    error = empty.call(ToolCall(id="c2", name="read_brief")).error
    assert error is not None and "available: none" in error


def test_unknown_tool(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    # allowlisted but not registered yet (H0-6b)
    result = tools.call(ToolCall(id="c1", name="search_paper_text", arguments={}))
    assert result.error is not None and "not implemented yet" in result.error
    # neither allowlisted nor registered
    result = tools.call(ToolCall(id="c2", name="nope", arguments={}))
    assert result.error is not None and "not available" in result.error


def test_invalid_arguments(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    missing = tools.call(ToolCall(id="c1", name="read_brief", arguments={}))
    assert missing.error is not None and "'text' is a required property" in missing.error
    assert "(required)" in missing.error  # the failed keyword is named
    # the jsonschema message quotes the offending value: it is cut, so a large wrong-typed draft
    # never reaches the result or the audit log in full
    huge = tools.call(ToolCall(id="c4", name="read_brief", arguments={"text": ["x" * 5000]}))
    prefix = "arguments do not match the schema at text (type): "
    assert huge.error is not None and huge.error.startswith(prefix)
    assert len(huge.error) == len(prefix) + MAX_ERROR_CHARS  # the jsonschema text is cut exactly
    assert "(type)" in huge.error and huge.error.endswith("…")
    wrong = tools.call(ToolCall(id="c2", name="read_brief", arguments={"text": "a", "times": 0}))
    assert wrong.error is not None and "times" in wrong.error
    extra = tools.call(ToolCall(id="c3", name="read_brief", arguments={"text": "a", "x": 1}))
    assert extra.error is not None and "Additional properties" in extra.error
    assert missing.output is wrong.output is extra.output is None


def test_tool_error(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    result = tools.call(ToolCall(id="c1", name="read_protocol"))
    assert result == ToolResult(
        call_id="c1", name="read_protocol", error="the brief has no versions yet"
    )


def test_unexpected_exception(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    result = tools.call(ToolCall(id="c1", name="list_papers"))
    assert result.output is None
    assert result.error == "list_papers failed with KeyError: 'missing'"
    assert "Traceback" not in result.error


def test_output_must_be_json(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store))
    result = tools.call(ToolCall(id="c1", name="read_paper_pages"))
    assert result.output is None
    assert result.error is not None and "not JSON" in result.error


def test_every_call_is_recorded(store: ProjectStore, registry: ToolRegistry) -> None:
    tools = StageTools(registry, context(store, by="scoping-agent"))
    tools.call(ToolCall(id="ok", name="read_brief", arguments={"text": "secret", "times": 1}))
    tools.call(ToolCall(id="bad", name="read_brief", arguments={"times": 1}))
    tools.call(ToolCall(id="no", name="record_decision", arguments={"text": "x"}))
    tools.call(ToolCall(id="err", name="read_protocol"))
    tools.call(ToolCall(id="huge", name="read_brief", arguments={"text": 7, "times": "y" * 5000}))
    events = [e for e in store.read("events") if e.kind == TOOL_CALL_EVENT]
    assert [e.data["call_id"] for e in events] == ["ok", "bad", "no", "err", "huge"]
    for event in events:
        assert event.stage == "scoping" and event.by == "scoping-agent"
        assert event.data["protocol_version"] == 2
        assert event.data["ms"] >= 0
        assert "secret" not in str(event.data)  # argument values are not copied into the log
        assert "arguments" not in event.data and "output" not in event.data
        assert len(event.data["error"] or "") <= MAX_ERROR_CHARS
    ok, bad, no, err, huge = events
    assert huge.data["ok"] is False and "y" * 5000 not in huge.data["error"]
    assert len(huge.data["error"]) == MAX_ERROR_CHARS  # cut, with the ellipsis
    assert ok.data["ok"] is True and ok.data["error"] is None
    assert ok.data["tool"] == "read_brief"
    assert ok.data["argument_keys"] == ["text", "times"]
    assert ok.data["output_chars"] > 0
    assert bad.data["ok"] is False and "required" in bad.data["error"]
    assert bad.data["output_chars"] == 0
    assert no.data["ok"] is False and "not available" in no.data["error"]
    assert err.data["ok"] is False and err.data["error"] == "the brief has no versions yet"


def test_works_with_the_fake_runtime(store: ProjectStore, registry: ToolRegistry) -> None:
    tracker = CostTracker(store, budget_usd=10.0)
    script = [
        FakeTurn.calls(
            ToolCall(id="a", name="read_brief", arguments={"text": "hi"}),
            ToolCall(id="b", name="record_decision", arguments={"text": "no"}),  # not at scoping
            ToolCall(id="c", name="read_protocol"),  # raises ToolError
        ),
        FakeTurn.final({"done": True}),
    ]
    runtime = FakeRuntime(script, tracker)
    tools = StageTools(registry, context(store))
    task = AgentTask(
        system="s",
        tools=tools.specs(),
        output_schema={"type": "object", "required": ["done"]},
        budget_remaining_usd=10.0,
        stage="scoping",
        protocol_version=2,
    )
    result = runtime.run(task, tools)
    assert result.ok and result.output == {"done": True}
    assert [t.result.error is None for t in result.trace] == [True, False, False]
    assert result.trace[0].result.output["echo"] == "hi"
    assert "not available" in (result.trace[1].result.error or "")
    assert result.trace[2].result.error == "the brief has no versions yet"
    # the audit trail has one event per call, next to the cost record
    assert len([e for e in store.read("events") if e.kind == TOOL_CALL_EVENT]) == 3
    assert len(store.read("costs")) == 2


def test_tool_context_refuses_an_object_that_is_not_a_store() -> None:
    """``ToolContext.store`` is typed ``Store``; the runtime check still refuses a non-store."""
    with pytest.raises(ValidationError):
        ToolContext(store=object(), checkpoint="scoping")  # type: ignore[arg-type]
