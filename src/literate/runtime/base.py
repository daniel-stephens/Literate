"""The runtime contract (SPEC §3.4): what a stage hands to a backend and what it gets back.

Stage code builds an :class:`AgentTask` (system prompt, messages, tool specs as JSON schema, output
schema, model hint, turn and budget limits) and calls ``runtime.run(task, tools)``. The runtime runs
the tool-use loop, calling back into the :class:`ToolExecutor` for every tool call, and returns an
:class:`AgentResult` with the final output, the tool-call trace, usage and cost. A result always
comes back; a failure is a ``stop_reason`` other than ``completed``, never a fake success.

Everything here is a plain pydantic record so the same task can be serialised and handed to a
runtime in another process (the Claude Agent SDK and Codex adapters, backlog H5-5).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Literal, Protocol, runtime_checkable

import jsonschema
from pydantic import BaseModel, ConfigDict, Field


class RuntimeConfigError(Exception):
    """A runtime cannot be built: a missing API key or an unusable setting (a user's problem)."""


class RuntimeModel(BaseModel):
    """Base for the runtime records: unknown fields are an error."""

    model_config = ConfigDict(extra="forbid")


class ToolSpec(RuntimeModel):
    """A tool the agent may call, described the way LLM APIs expect it."""

    name: str = Field(min_length=1)
    description: str
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    """JSON schema of the arguments object."""


class ToolCall(RuntimeModel):
    """One tool invocation requested by the model."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(RuntimeModel):
    """What a tool returned for one call; ``error`` set means it failed and ``output`` is empty."""

    call_id: str
    name: str
    output: Any = None
    error: str | None = None


class Message(RuntimeModel):
    """One conversation turn: tool calls on assistant messages, results on ``tool`` messages."""

    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_result: ToolResult | None = None


AGENT_FIRST_CUE = "(The conversation starts with your own messages, which follow.)"
"""The user turn put before a history that begins with the assistant, for a provider whose first
turn must be the user's: the scoping interview opens with the agent's question (H9-1d, #668)."""


TRANSCRIPT_NOTE = (
    'The conversation so far. "You" marks your own earlier messages, "Person" what the person'
    ' wrote, and "System" a note from the application, not from the person.'
)
"""The first line of a labelled :func:`transcript`, so the labels cannot be misread: in a single
user message, "You:" could otherwise be taken as the person addressing the agent."""
SYSTEM_PREFIX = "[system] "
"""How a stage marks the application's own note among the person's messages (a failed turn, a
draft that is ready): it is not the person's, and a labelled transcript says so."""


def transcript(messages: list[Message]) -> str:
    """``messages`` as one text, for a runtime that takes a single prompt.

    A history with no assistant turn is its messages one after another, as written. Once the
    assistant has spoken, the text opens with :data:`TRANSCRIPT_NOTE` and every turn says who
    spoke ("You", "Person", or "System" for the application's notes), or the agent's own earlier
    words would read as the person's.
    """
    spoken = [m for m in messages if m.content]
    if not any(m.role == "assistant" for m in spoken):
        return "\n\n".join(m.content for m in spoken)
    who = {"user": "Person", "assistant": "You", "tool": "Tool"}
    lines = [TRANSCRIPT_NOTE]
    for message in spoken:
        if message.role == "user" and message.content.startswith(SYSTEM_PREFIX):
            lines.append(f"System: {message.content[len(SYSTEM_PREFIX) :]}")
        else:
            lines.append(f"{who[message.role]}: {message.content}")
    return "\n\n".join(lines)


class Usage(RuntimeModel):
    """Token counts summed over every model call of one run."""

    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    calls: int = Field(default=0, ge=0)


class AgentTask(RuntimeModel):
    """Everything a runtime needs to run one agent step."""

    system: str
    messages: list[Message] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    output_schema: dict[str, Any] | None = None
    """JSON schema the final output must satisfy; ``None`` accepts any output."""
    output_rules: dict[str, Any] | None = None
    """A second JSON schema the output must also satisfy, checked by the runtime after
    ``output_schema`` and never sent to the model, so it may use keywords (``if``/``then``) that a
    provider's tool schema may refuse. A submission that breaks it gets a correction turn."""
    model: str | None = None
    """Model hint; the runtime's default applies when ``None``. Names are config, not code."""
    max_turns: int = Field(default=10, ge=1)
    max_output_tokens: int = Field(default=4096, ge=1)
    budget_remaining_usd: float = Field(ge=0.0)
    """A per-task cap: the runtime stops with ``budget`` once the task's own spending plus the next
    call's estimate would exceed it. The cost tracker's run-wide budget applies on top."""
    stage: str | None = None
    protocol_version: int = Field(default=0, ge=0)
    seed: int | None = None


StopReason = Literal["completed", "max_turns", "budget", "error", "invalid_output"]


class TraceEntry(RuntimeModel):
    """A tool call and what came back, in the order they happened."""

    turn: int = Field(ge=1)
    call: ToolCall
    result: ToolResult


class AgentResult(RuntimeModel):
    """The outcome of :meth:`AgentRuntime.run`."""

    output: Any = None
    """The final output, already validated against the task's schema when ``stop_reason`` is
    ``completed``; the raw (invalid) output when it is ``invalid_output``; ``None`` otherwise."""
    trace: list[TraceEntry] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    cost_usd: float = Field(default=0.0, ge=0.0)
    model: str
    runtime: str
    stop_reason: StopReason
    error: str | None = None
    turns: int = Field(default=0, ge=0)

    @property
    def ok(self) -> bool:
        """``True`` only for a completed, schema-valid run."""
        return self.stop_reason == "completed"


@runtime_checkable
class ToolExecutor(Protocol):
    """What the runtime calls back into for each tool call (the registry of backlog H0-6)."""

    def call(self, call: ToolCall) -> ToolResult:
        """Run one tool call; failures come back as ``error`` on the result, not as exceptions."""
        ...


@runtime_checkable
class AgentRuntime(Protocol):
    """A backend that runs one :class:`AgentTask` to an :class:`AgentResult`."""

    name: str

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run the tool-use loop; always returns a result and never raises for agent failures."""
        ...


def prompt_hash(task: AgentTask) -> str:
    """Stable sha256 of system prompt, messages, tool specs and schema: what the model saw."""
    payload = {
        "system": task.system,
        "messages": [m.model_dump(mode="json") for m in task.messages],
        "tools": [t.model_dump(mode="json") for t in task.tools],
        "output_schema": task.output_schema,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


SUBMIT_TOOL = "submit_output"
"""The synthetic tool every runtime offers for the final output (reserved in the tool registry)."""


MAX_CORRECTIONS = 2
"""How many times a run may resubmit after a submission fails the output schema; the next failure
ends the run as ``invalid_output``. Every runtime applies the same bound, and a run that reaches
``max_turns`` with its last submission rejected and never corrected is ``invalid_output`` with that
reason too (a budget stop or an API error keeps its own stop reason)."""


LAST_TURN = f"This is your last turn: call {SUBMIT_TOOL} now with your best answer."
"""The user message a runtime adds before a task's last allowed turn (H6-7)."""


def last_turn_notice(task: AgentTask, turn: int) -> Message | None:
    """The :data:`LAST_TURN` message to send before ``turn``, or ``None``.

    Only for a task with an output schema, on its last turn, when it has more than one: a model
    that is still reading then knows it must submit.
    """
    if task.output_schema is None or task.max_turns < 2 or turn != task.max_turns:
        return None
    return Message(role="user", content=LAST_TURN)


def rejection(problem: str) -> str:
    """The ``submit_output`` tool result that tells the model why its submission was rejected."""
    return f"rejected: {problem.rstrip('.')}. Fix this and call {SUBMIT_TOOL} again."


def uncorrected(problem: str, max_turns: int) -> str:
    """The ``invalid_output`` error of a run whose last rejected submission was never corrected."""
    return f"{problem} (not corrected within {max_turns} turns)"


def no_more_corrections(count: int) -> str:
    """The refusal of a submission after ``count`` rejected ones (``MAX_CORRECTIONS`` used up)."""
    return f"no more corrections: {count} submissions were rejected; the run ends"


def submission_problem(output: Any, task: AgentTask) -> str | None:
    """Why ``output`` breaks ``task``'s output schema, then its rules; ``None`` when it is valid."""
    return check_submission(output, task.output_schema, task.output_rules)


def check_submission(
    output: Any, schema: dict[str, Any] | None, rules: dict[str, Any] | None
) -> str | None:
    """Why ``output`` breaks ``schema``, then ``rules``; ``None`` when it meets both. The one place
    the order is set, for runtimes that hold a task and for the MCP server, which holds neither."""
    return validate_output(output, schema) or validate_output(output, rules)


_ECHO_CHARS = 80
"""How much of an offending value a validation message repeats."""


def _schema_message(exc: jsonschema.ValidationError) -> str:
    """``exc``'s message, without repeating a long value: a length breach is told by its count,
    and a ``pattern``, ``enum`` or ``not pattern`` breach quotes at most :data:`_ECHO_CHARS` of the
    value. An ``enum`` or a ``pattern`` with a ``$comment`` is told by that comment, which says
    what is allowed in the agent's own terms instead of quoting the values or the regex; a list
    with too few or too many items adds its ``$comment`` to the count."""
    rule, bound, value = exc.validator, exc.validator_value, exc.instance
    comment = exc.schema.get("$comment") if isinstance(exc.schema, dict) else None
    if rule in ("minItems", "maxItems", "minLength", "maxLength") and hasattr(value, "__len__"):
        unit = "items" if str(rule).endswith("Items") else "characters"
        limit = "at least" if str(rule).startswith("min") else "at most"
        counted = f"has {len(value)} {unit}, needs {limit} {bound}"
        # a list whose rule says in words what belongs in it tells the agent what to do (#747)
        return f"{counted}: {comment}" if unit == "items" and isinstance(comment, str) else counted
    shown = repr(value)
    if len(shown) > _ECHO_CHARS:
        shown = shown[: _ECHO_CHARS - 1] + "…"
    if rule == "pattern":
        if isinstance(comment, str):  # a rule that says in words what the pattern asks (#424)
            return f"{shown} is not allowed: {comment}"
        return f"{shown} does not match {bound!r}"
    if rule == "enum":
        if isinstance(comment, str):  # a rule that lists the allowed values in words (H8-14)
            return f"{shown} is not allowed: {comment}"
        return f"{shown} is not one of {bound!r}"
    if rule in ("minimum", "maximum"):  # a very large number is not repeated whole (#435)
        limit = "at least" if rule == "minimum" else "at most"
        return f"{shown} is out of range: it must be {limit} {bound}"
    if rule == "contains" and isinstance(bound, dict) and isinstance(bound.get("$comment"), str):
        return str(bound["$comment"])  # a rule that names what is missing says it in its comment
    if rule == "not" and isinstance(bound, dict) and isinstance(bound.get("$comment"), str):
        # a rule that says what must not hold, in its comment, after the value that breaks it
        return f"{shown}: {bound['$comment']}" if isinstance(value, str) else str(bound["$comment"])
    if rule == "not" and isinstance(bound, dict) and set(bound) == {"pattern"}:
        return f"{shown} must not match {bound['pattern']!r}"
    return str(exc.message)


_BREACH = "output does not match the schema at "
_BREACH_PARTS = re.compile(re.escape(_BREACH) + r"(\S+): (.*)", re.DOTALL)


def schema_breach(error: str) -> tuple[str, str] | None:
    """``(path, what was wrong)`` of an error :func:`validate_output` gave for an output that
    breaks its schema or rules, or ``None`` for any other text. The wording lives here only, so a
    stage that turns the error into a plain sentence cannot drift from it (#448)."""
    found = _BREACH_PARTS.match(error)
    return (found.group(1), found.group(2)) if found else None


def _not_finite(value: Any, path: str = "") -> str | None:
    """The path of the first NaN or infinite number in ``value``, or ``None`` (#435)."""
    if isinstance(value, float) and not math.isfinite(value):
        return path or "<root>"
    items: Any = ()
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list):
        items = enumerate(value)
    for key, item in items:
        found = _not_finite(item, f"{path}/{key}" if path else str(key))
        if found is not None:
            return found
    return None


def validate_output(output: Any, schema: dict[str, Any] | None) -> str | None:
    """Check ``output`` against a JSON ``schema``: ``None`` if valid, else the error message."""
    if schema is None:
        return None
    where = _not_finite(output)
    if where is not None:  # NaN and Infinity are not JSON, and no schema keyword refuses NaN
        return f"{_BREACH}{where}: the number is not finite (NaN or Infinity); give a plain number"
    try:
        jsonschema.validate(output, schema)
    except jsonschema.ValidationError as exc:
        exc = _chosen_branch(_outer_any_of(exc), exc)
        message = f"{_BREACH}{_path(exc)}: {_schema_message(exc)}"
        others = _same_rule_elsewhere(output, schema, exc)
        if others:
            message += f" (the same holds at {', '.join(others)}: correct them all at once)"
        return message
    except jsonschema.SchemaError as exc:
        return f"the output schema itself is invalid: {exc.message}"
    return None


def _path(exc: jsonschema.ValidationError) -> str:
    return "/".join(str(p) for p in exc.absolute_path) or "<root>"


def _outer_any_of(exc: jsonschema.ValidationError) -> jsonschema.ValidationError:
    """The outermost ``anyOf`` breach ``exc`` was chosen from, else ``exc``: ``jsonschema`` picks
    a branch's error by its own heuristic, which :func:`_chosen_branch` replaces."""
    outer, at = exc, exc.parent
    while isinstance(at, jsonschema.ValidationError):
        if at.validator == "anyOf":
            outer = at
        at = at.parent
    return outer


def _misfit(errors: list[jsonschema.ValidationError]) -> bool:
    """Whether a branch's ``errors`` show the value was not meant for it: an ``enum`` it fails (a
    category question against the shape for other types) or a ``type`` at the branch's own root
    (an object against ``{"type": "null"}``)."""
    return any(
        e.validator == "enum" or (e.validator == "type" and not e.relative_path) for e in errors
    )


def _chosen_branch(
    exc: jsonschema.ValidationError, fallback: jsonschema.ValidationError
) -> jsonschema.ValidationError:
    """For an ``anyOf`` breach ``exc``, the error of the one branch the value meant; else
    ``fallback``, the error ``jsonschema`` chose itself.

    Branches the value does not fit (:func:`_misfit`) are set aside. If one branch has fewer
    errors than every other left, its error is told: "categories is a required property", not
    "'category' is not one of ['text', …]", which named a value the agent may use and left it
    nothing to correct (#559). With no branch left, or a tie, ``jsonschema``'s choice stands, so a
    message is never less specific than before.
    """
    if exc.validator != "anyOf" or not exc.context:
        return fallback
    branches: dict[str | int, list[jsonschema.ValidationError]] = {}
    for error in exc.context:
        branches.setdefault(error.relative_schema_path[0], []).append(error)
    meant = sorted((errs for errs in branches.values() if not _misfit(errs)), key=len)
    if not meant or (len(meant) > 1 and len(meant[0]) == len(meant[1])):
        return fallback
    inner = meant[0][0]
    deeper = jsonschema.exceptions.best_match(inner.context) if inner.context else None
    return _chosen_branch(inner, deeper or inner)


def _same_rule_elsewhere(
    output: Any, schema: dict[str, Any], exc: jsonschema.ValidationError
) -> list[str]:
    """Other paths that break the same commented ``not`` rule as ``exc``: a draft with three
    negated exclusion criteria is told of all three in one correction, not one per correction,
    which used up the corrections in the live eval (#559)."""
    if exc.validator != "not" or not isinstance(exc.validator_value, dict):
        return []
    comment = exc.validator_value.get("$comment")
    if not isinstance(comment, str):
        return []
    validator = jsonschema.validators.validator_for(schema)(schema)
    found: list[str] = []
    for error in validator.iter_errors(output):
        for each in [error, *(error.context or ())]:
            rule = each.validator_value
            if (
                each.validator == "not"
                and isinstance(rule, dict)
                and rule.get("$comment") == comment
            ):
                found.append(_path(each))
    first = _path(exc)
    return sorted({p for p in found if p != first})


def estimate_tokens(text: str) -> int:
    """Rough token count for budget checks before a call: about four characters per token."""
    return max(1, len(text) // 4)


def task_text(task: AgentTask, messages: list[Message] | None = None) -> str:
    """All prompt text the model will see, for token estimates before a call.

    Args:
        task: The task (system prompt and tool specs).
        messages: The conversation so far, including tool results; defaults to ``task.messages``.
    """
    parts = [task.system]
    for message in task.messages if messages is None else messages:
        parts.append(message.content)
        parts.extend(json.dumps(c.model_dump(mode="json")) for c in message.tool_calls)
        if message.tool_result is not None:
            parts.append(json.dumps(message.tool_result.model_dump(mode="json")))
    parts.extend(json.dumps(t.model_dump(mode="json")) for t in task.tools)
    return "\n".join(parts)


_KEY_LIKE = re.compile(r"\bs?sk-[A-Za-z0-9_\-*]{6,}")
"""An API key or a provider's masked echo of one (``sk-…``, ``sk-proj-…``, ``sk-ant-…``).

The optional leading ``s`` is there because OpenAI echoes the key as given: a key pasted with a
stray character (``ssk-proj-…``, seen in the 2026-10-20 eval) must be caught too."""


def redact_secrets(text: str) -> str:
    """``text`` with anything that looks like an API key, even masked, replaced by ``sk-***``.

    Provider errors (an invalid key, for one) echo part of the key; that text reaches events,
    results and logs, so the runtimes pass every exception message through this first.
    """
    return _KEY_LIKE.sub("sk-***", text)
