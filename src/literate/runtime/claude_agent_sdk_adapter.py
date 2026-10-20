"""The ``claude_agent_sdk`` runtime: a stage run through the Claude Agent SDK (SPEC §3.4, H5-5).

The SDK drives Claude Code's agent loop. This adapter bridges the stage's tools into it as an
in-process MCP server (``create_sdk_mcp_server``): every tool call goes through the
:class:`~literate.runtime.base.ToolExecutor` the stage gave, so the allowlist and the ``tool.call``
audit events are unchanged, and a ``submit_output`` tool, checked against the output schema,
carries the final output. Claude Code's own tools (files, shell, web) are not offered.

The SDK reports the run's cost and usage at the end, so the budget is enforced per run: a run is
refused with no budget left, the SDK gets the remaining budget as ``max_budget_usd``, and the cost
charged is the larger of the SDK's figure and the price table's (:meth:`CostTracker.record`).

The prompt is sent in streaming-input mode (an async iterable of one user message), which the SDK
needs for in-process MCP tools. The task's messages are joined into that one message without their
roles; that is enough for today's stages, whose tasks carry a single user message.

The SDK is imported lazily and can be injected (``sdk=``), so tests run without it and without a
model; no API key is used by this module directly.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import AsyncIterator
from typing import Any

import anyio

from literate.runtime.base import (
    MAX_CORRECTIONS,
    SUBMIT_TOOL,
    AgentResult,
    AgentTask,
    ToolCall,
    ToolExecutor,
    ToolResult,
    TraceEntry,
    Usage,
    no_more_corrections,
    prompt_hash,
    redact_secrets,
    rejection,
    submission_problem,
)
from literate.runtime.cost import CostTracker

NAME = "claude_agent_sdk"
DEFAULT_MODEL = "claude-haiku-4-5"
SERVER = "literate"
"""The MCP server name; tools appear to the model as ``mcp__literate__<tool>``."""
SUBMIT_HINT = (
    "\n\nWhen you are done, call the `submit_output` tool once with the final output; its "
    "parameters are the output schema. Use only the tools offered."
)


def _tool_name(name: str) -> str:
    return f"mcp__{SERVER}__{name}"


class ClaudeAgentSdkRuntime:
    """Runs an :class:`AgentTask` through the Claude Agent SDK's ``query``."""

    name = NAME

    def __init__(self, tracker: CostTracker, *, model: str | None = None, sdk: Any = None) -> None:
        """Build the runtime.

        Args:
            tracker: Enforces the budget and records the run's cost.
            model: Default model when a task gives no hint.
            sdk: The ``claude_agent_sdk`` module (imported on first use when ``None``).
        """
        self._tracker = tracker
        self._model = model or DEFAULT_MODEL
        self._sdk = sdk

    @property
    def model(self) -> str:
        """The default model for tasks without a hint."""
        return self._model

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run ``task`` to an :class:`AgentResult`; every failure is a result, never a raise."""
        model = task.model or self._model
        remaining = min(task.budget_remaining_usd, self._tracker.remaining())
        if remaining <= 0:
            return self._result(model, "budget", error="no budget left for this run")
        sdk = self._sdk or importlib.import_module("claude_agent_sdk")
        state: dict[str, Any] = {"output": None, "trace": [], "problem": None, "rejected": 0}
        server = sdk.create_sdk_mcp_server(name=SERVER, tools=self._bridge(sdk, task, tools, state))
        options = sdk.ClaudeAgentOptions(
            system_prompt=task.system + SUBMIT_HINT,
            mcp_servers={SERVER: server},
            tools=[],  # none of Claude Code's own tools
            allowed_tools=[_tool_name(t.name) for t in task.tools] + [_tool_name(SUBMIT_TOOL)],
            max_turns=task.max_turns,
            max_budget_usd=remaining,
            model=model,
            permission_mode="dontAsk",
        )
        prompt = "\n\n".join(m.content for m in task.messages if m.content)
        try:
            final = anyio.run(self._drive, sdk, prompt, options)
        except Exception as exc:  # a CLI or connection failure is a recorded error
            # What the CLI spent before failing is not reported: a zero entry marks the run in
            # costs.jsonl and the error says the cost is unknown.
            cost = self._charge(task, model, Usage(), None)
            return self._result(
                model,
                "error",
                error=redact_secrets(f"{type(exc).__name__}: {exc}; the run's cost is unknown"),
                trace=state["trace"],
                cost=cost,
            )
        usage = _usage(getattr(final, "usage", None))
        cost = self._charge(task, model, usage, getattr(final, "total_cost_usd", None))
        turns = int(getattr(final, "num_turns", 0) or 0)
        common = {"trace": state["trace"], "usage": usage, "cost": cost, "turns": turns}
        if final is None:
            return self._result(model, "error", error="the SDK returned no result", **common)
        subtype = str(getattr(final, "subtype", ""))
        if state["output"] is not None:
            return self._result(model, "completed", output=state["output"], **common)
        if "max_turns" in subtype:
            if state["problem"] is not None:  # the last submission was never corrected
                return self._result(
                    model, "invalid_output", error=f"{state['problem']} ({subtype})", **common
                )
            return self._result(model, "max_turns", error=subtype, **common)
        if "budget" in subtype:
            return self._result(model, "budget", error=subtype, **common)
        if subtype.startswith("error") or getattr(final, "is_error", False):
            detail = _sdk_error(final)
            return self._result(
                model,
                "error",
                error=redact_secrets(f"{subtype or 'error'}: {detail}" if detail else subtype),
                **common,
            )
        problem = state["problem"] or redact_secrets(
            f"no submit_output call ({subtype or 'no subtype'})"
        )
        return self._result(model, "invalid_output", error=problem, **common)

    def _bridge(
        self, sdk: Any, task: AgentTask, tools: ToolExecutor, state: dict[str, Any]
    ) -> list[Any]:
        """SDK tools that call the stage's executor, and ``submit_output``."""
        bridged = []
        for spec in task.tools:
            bridged.append(
                sdk.tool(spec.name, spec.description, spec.parameters)(
                    _caller(spec.name, tools, state)
                )
            )
        schema = task.output_schema or {"type": "object"}

        async def submit(arguments: dict[str, Any]) -> dict[str, Any]:
            if state["output"] is not None:
                return _text("the output was already submitted; the first stands", is_error=True)
            if state["rejected"] > MAX_CORRECTIONS:
                return _text(no_more_corrections(state["rejected"]), is_error=True)
            problem = submission_problem(arguments, task)
            if problem is not None:
                state["problem"] = problem
                state["rejected"] += 1
                return _text(rejection(problem), is_error=True)
            state["output"] = arguments
            return _text("submitted")

        bridged.append(sdk.tool(SUBMIT_TOOL, "Submit the final output.", schema)(submit))
        return bridged

    async def _drive(self, sdk: Any, prompt: str, options: Any) -> Any:
        final = None
        async for message in sdk.query(prompt=_stream(prompt), options=options):
            if type(message).__name__ == "ResultMessage":
                final = message
        return final

    def _charge(self, task: AgentTask, model: str, usage: Usage, reported: float | None) -> float:
        record = self._tracker.record(
            runtime=NAME,
            model=model,
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            stage=task.stage,
            prompt_hash=prompt_hash(task),
            protocol_version=task.protocol_version,
            reported_usd=reported,
        )
        return record.usd

    def _result(
        self,
        model: str,
        stop: Any,
        *,
        output: Any = None,
        error: str | None = None,
        trace: list[TraceEntry] | None = None,
        usage: Usage | None = None,
        cost: float = 0.0,
        turns: int = 0,
    ) -> AgentResult:
        return AgentResult(
            output=output,
            trace=trace or [],
            usage=usage or Usage(),
            cost_usd=cost,
            model=model,
            runtime=NAME,
            stop_reason=stop,
            error=error,
            turns=turns,
        )


def _caller(name: str, tools: ToolExecutor, state: dict[str, Any]) -> Any:
    async def call(arguments: dict[str, Any]) -> dict[str, Any]:
        trace: list[TraceEntry] = state["trace"]
        tool_call = ToolCall(id=f"sdk-{len(trace) + 1}", name=name, arguments=arguments or {})
        try:  # on a worker thread: a slow tool must not stall the SDK's event loop
            result = await anyio.to_thread.run_sync(tools.call, tool_call)
        except Exception as exc:  # the agent must see the failure; the run must not die
            result = ToolResult(
                call_id=tool_call.id,
                name=name,
                error=redact_secrets(f"{type(exc).__name__}: {exc}"),
            )
        trace.append(TraceEntry(turn=len(trace) + 1, call=tool_call, result=result))
        if result.error is not None:
            return _text(result.error, is_error=True)
        return _text(json.dumps(result.output, default=str))

    return call


async def _stream(prompt: str) -> AsyncIterator[dict[str, Any]]:
    """The prompt as the SDK's streaming input: one user message."""
    yield {
        "type": "user",
        "message": {"role": "user", "content": prompt},
        "parent_tool_use_id": None,
        "session_id": "default",
    }


def _sdk_error(final: Any) -> str:
    """The error text the SDK put on its result message, if any."""
    errors = getattr(final, "errors", None)
    if isinstance(errors, list) and errors:
        return "; ".join(str(e) for e in errors)
    result = getattr(final, "result", None)
    return str(result) if result else ""


def _text(text: str, *, is_error: bool = False) -> dict[str, Any]:
    reply: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        reply["is_error"] = True
    return reply


def _usage(raw: Any) -> Usage:
    if not isinstance(raw, dict):
        return Usage()
    tokens_in = sum(
        int(raw.get(k, 0) or 0)
        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    return Usage(tokens_in=tokens_in, tokens_out=int(raw.get("output_tokens", 0) or 0), calls=1)
