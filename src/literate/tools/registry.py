"""The tool registry and the per-checkpoint executor (SPEC §3.5).

Every stage tool is a :class:`Tool`: a name, a description, a JSON schema for its arguments and a
function ``fn(context, arguments)``. Tools are collected in one :class:`ToolRegistry`.
:class:`StageTools` is what a runtime calls back into (the ``ToolExecutor`` of
``literate.runtime.base``): it holds one checkpoint's allowlist, offers the model the specs of the
allowed tools that exist, and runs a call only if the tool is allowed and the arguments match the
schema. Every failure comes back as an error ``ToolResult``, not an exception. Every call,
successful or not, is summarised as a ``tool.call`` event in ``events.jsonl``; the one thing that
does raise is that audit write failing (a store error), because a call that cannot be audited must
not look like success. Both runtimes turn such an exception into an error result.

Design rule 1: no tool can be named ``approve`` or ``send_back``, so an agent can never be handed
one. ``submit_output`` is reserved for the runtime's synthetic final-answer tool.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from literate.core.models import Event
from literate.core.store_api import Store
from literate.runtime.base import ToolCall, ToolResult, ToolSpec
from literate.tools.allowlists import ordered_allowed_tools

RESERVED_NAMES: frozenset[str] = frozenset({"approve", "send_back", "submit_output"})
"""Names a tool may never have: the two human-only stage actions and the runtime's output tool."""

TOOL_CALL_EVENT = "tool.call"
"""``Event.kind`` of the summary recorded for every tool call."""

NO_ARGUMENTS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
"""The arguments schema of a tool that takes none; the default for :class:`Tool`."""

MAX_ERROR_CHARS = 300
"""Validation messages quote the offending value; they are cut here so a 20 KB draft sent as the
wrong type does not end up in the audit log."""


class RegistryError(Exception):
    """A tool could not be registered or looked up."""


class ToolError(Exception):
    """Raised by a tool for an expected failure; its message goes back to the agent unchanged."""


class ToolContext(BaseModel):
    """What a tool function gets besides its arguments: the project and where the agent is."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    store: Store
    checkpoint: str
    protocol_version: int = Field(default=0, ge=0)
    by: str = "agent"
    """Who is calling; recorded on every event and on anything a tool drafts."""
    withheld: frozenset[str] = frozenset()
    """Papers whose text the tools do not give this agent: for the chat, the calibration papers
    nobody has answered yet (rule 5). A stage's own agent reads every paper."""


ToolFunction = Callable[[ToolContext, dict[str, Any]], Any]


class Tool(BaseModel):
    """One registered tool: how the model sees it (``spec``) and what runs when it is called."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True, extra="forbid")

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_]*$")
    description: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=lambda: dict(NO_ARGUMENTS))
    """JSON schema of the arguments object."""
    fn: ToolFunction = Field(exclude=True, repr=False)

    @field_validator("name")
    @classmethod
    def _not_reserved(cls, name: str) -> str:
        if name in RESERVED_NAMES:
            raise ValueError(f"{name!r} is a reserved tool name")
        return name

    @field_validator("parameters")
    @classmethod
    def _valid_schema(cls, parameters: dict[str, Any]) -> dict[str, Any]:
        try:
            jsonschema.Draft202012Validator.check_schema(parameters)
        except jsonschema.SchemaError as exc:
            raise ValueError(f"invalid JSON schema for the arguments: {exc.message}") from exc
        if parameters.get("type") != "object":
            raise ValueError("the arguments schema must describe an object")
        return parameters

    @property
    def spec(self) -> ToolSpec:
        """The tool as the runtime contract describes it to the model."""
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        """``None`` when ``arguments`` match the schema, else a short error message.

        The message names the path and the failed schema keyword; the ``jsonschema`` text, which
        quotes the offending value, is cut at :data:`MAX_ERROR_CHARS`.
        """
        try:
            jsonschema.validate(arguments, self.parameters)
        except jsonschema.ValidationError as exc:
            path = "/".join(str(p) for p in exc.absolute_path) or "<root>"
            return (
                f"arguments do not match the schema at {path} ({exc.validator}): "
                f"{shorten(exc.message)}"
            )
        return None


class ToolRegistry:
    """All stage tools by name. One registry serves every checkpoint; allowlists do the scoping."""

    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Tool) -> Tool:
        """Add ``tool``; returns it so registration can be chained.

        A reserved name or an invalid schema is refused earlier, when the :class:`Tool` is built
        (pydantic ``ValidationError``, a ``ValueError``); :meth:`tool` and :meth:`add` report those
        as :class:`RegistryError` too.

        Raises:
            RegistryError: a tool with that name is already registered.
        """
        if tool.name in self._tools:
            raise RegistryError(f"a tool named {tool.name!r} is already registered")
        self._tools[tool.name] = tool
        return tool

    def tool(
        self, name: str, description: str, parameters: dict[str, Any] | None = None
    ) -> Callable[[ToolFunction], ToolFunction]:
        """Decorator form of :meth:`add`: ``@registry.tool("read_brief", "…", schema)``."""

        def decorate(fn: ToolFunction) -> ToolFunction:
            self.add(name, description, fn, parameters)
            return fn

        return decorate

    def add(
        self,
        name: str,
        description: str,
        fn: ToolFunction,
        parameters: dict[str, Any] | None = None,
    ) -> Tool:
        """Build a :class:`Tool` and register it; every refusal is a :class:`RegistryError`.

        Raises:
            RegistryError: reserved or malformed name, invalid schema, or duplicate name.
        """
        try:
            tool = Tool(
                name=name,
                description=description,
                parameters=dict(NO_ARGUMENTS) if parameters is None else parameters,
                fn=fn,
            )
        except ValidationError as exc:
            problems = "; ".join(str(e["msg"]) for e in exc.errors())
            raise RegistryError(f"cannot register tool {name!r}: {problems}") from exc
        return self.register(tool)

    def get(self, name: str) -> Tool:
        """The tool called ``name``.

        Raises:
            RegistryError: no such tool.
        """
        try:
            return self._tools[name]
        except KeyError:
            raise RegistryError(f"no tool named {name!r} is registered") from None

    def spec(self, name: str) -> ToolSpec:
        """The :class:`ToolSpec` of the tool called ``name`` (see :meth:`get`)."""
        return self.get(name).spec

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self._tools))

    def __len__(self) -> int:
        return len(self._tools)

    def names(self) -> list[str]:
        """Registered tool names, sorted."""
        return list(self)


class StageTools:
    """The tools one checkpoint's agent may call: a ``ToolExecutor`` with allowlist and audit."""

    def __init__(self, registry: ToolRegistry, context: ToolContext) -> None:
        """
        Args:
            registry: Where the tools live.
            context: The project, checkpoint and protocol version every tool call runs under.

        Raises:
            ValueError: the context's checkpoint has no allowlist.
        """
        self._registry = registry
        self._context = context
        self._allowed = ordered_allowed_tools(context.checkpoint, context.store.meta.review_type)

    @property
    def checkpoint(self) -> str:
        """The checkpoint this executor serves."""
        return self._context.checkpoint

    @property
    def context(self) -> ToolContext:
        """The project, checkpoint, protocol version and caller the tool calls run under."""
        return self._context

    @property
    def allowed(self) -> list[str]:
        """Every tool name on the allowlist, registered or not, sorted."""
        return list(self._allowed)

    def available(self) -> list[str]:
        """The allowed tools that are registered, sorted: what the model is offered."""
        return [name for name in self._allowed if name in self._registry]

    def specs(self) -> list[ToolSpec]:
        """Specs of :meth:`available`, for ``AgentTask.tools``."""
        return [self._registry.spec(name) for name in self.available()]

    def call(self, call: ToolCall) -> ToolResult:
        """Run one tool call; every failure is an error result and every call is recorded."""
        started = time.monotonic()
        result, output_chars = self._run(call)
        self._record(call, result, output_chars, time.monotonic() - started)
        return result

    def _run(self, call: ToolCall) -> tuple[ToolResult, int]:
        """The result and the size of its serialised output (0 on failure)."""

        def failed(message: str) -> tuple[ToolResult, int]:
            return ToolResult(call_id=call.id, name=call.name, error=message), 0

        if call.name not in self._allowed:
            return failed(
                f"tool {call.name!r} is not available at checkpoint {self.checkpoint!r}; "
                f"available: {', '.join(self.available()) or 'none'}"
            )
        if call.name not in self._registry:
            return failed(f"tool {call.name!r} is not implemented yet")
        tool = self._registry.get(call.name)
        problem = tool.validate_arguments(call.arguments)
        if problem is not None:
            return failed(problem)
        try:
            output = tool.fn(self._context, dict(call.arguments))
        except ToolError as exc:
            return failed(str(exc))
        except Exception as exc:  # the agent must see the failure; the stage must not die
            return failed(f"{call.name} failed with {type(exc).__name__}: {exc}")
        try:
            serialised = json.dumps(output)
        except (TypeError, ValueError) as exc:
            return failed(f"{call.name} returned a value that is not JSON: {exc}")
        return ToolResult(call_id=call.id, name=call.name, output=output), len(serialised)

    def _record(self, call: ToolCall, result: ToolResult, output_size: int, seconds: float) -> None:
        self._context.store.append(
            "events",
            Event(
                kind=TOOL_CALL_EVENT,
                stage=self.checkpoint,
                by=self._context.by,
                data={
                    "tool": call.name,
                    "call_id": call.id,
                    "argument_keys": sorted(call.arguments),
                    "ok": result.error is None,
                    "error": None if result.error is None else shorten(result.error),
                    "output_chars": output_size,
                    "ms": round(seconds * 1000, 1),
                    "protocol_version": self._context.protocol_version,
                },
            ),
        )


def shorten(text: str, limit: int = MAX_ERROR_CHARS) -> str:
    """``text`` on one line and cut to ``limit`` characters, for messages that reach the log."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
