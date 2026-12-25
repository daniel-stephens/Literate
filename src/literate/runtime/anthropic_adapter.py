"""The ``anthropic`` runtime: the Messages API with client-side tool use.

Ported in spirit from the prototype's ``agents/services/llm_service.py`` (``AnthropicClient``),
which called ``messages.create``; here the call sits inside the same tool-use loop the openai
runtime runs, with retries, usage accounting and budget checks.

The final output is requested through a synthetic ``submit_output`` tool whose parameters are the
task's output schema, so the loop is uniform: a turn either calls tools, submits the output, or
answers in text (which is the output only when no schema was asked for). The Messages API has no
seed parameter, so ``AgentTask.seed`` is not sent.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from typing import Any, Protocol

import anthropic

from literate.runtime.base import (
    AGENT_FIRST_CUE,
    MAX_CORRECTIONS,
    SUBMIT_TOOL,
    AgentResult,
    AgentTask,
    Message,
    RuntimeConfigError,
    StopReason,
    ToolCall,
    ToolExecutor,
    ToolResult,
    TraceEntry,
    Usage,
    estimate_tokens,
    last_turn_notice,
    prompt_hash,
    redact_secrets,
    rejection,
    submission_problem,
    task_text,
    uncorrected,
)
from literate.runtime.cost import BudgetExceededError, CostTracker

API_KEY_ENV = "ANTHROPIC_API_KEY"
MODEL_ENV = "LITERATE_ANTHROPIC_MODEL"
DEFAULT_MODEL = "claude-haiku-4-5"
NUDGE = (
    f"Your final answer must be submitted by calling the `{SUBMIT_TOOL}` tool with the fields the "
    "schema requires. Call it now."
)
# Blocks we can echo back unchanged. Anything else (server tools, web search results) would need
# a follow-up this adapter does not request, so it is an error rather than a fake success.
_PASSTHROUGH = frozenset({"text", "tool_use", "thinking", "redacted_thinking"})
_NORMAL_STOPS = frozenset({"end_turn", "tool_use", "stop_sequence"})


class MessagesClient(Protocol):
    """The slice of the Anthropic client the adapter uses; tests supply an in-memory stand-in."""

    @property
    def messages(self) -> Any: ...


class AnthropicRuntime:
    """Runs an :class:`AgentTask` through the Anthropic Messages API."""

    name = "anthropic"
    retryable = (
        anthropic.RateLimitError,
        anthropic.APIConnectionError,
        anthropic.APITimeoutError,
        anthropic.InternalServerError,
    )

    def __init__(
        self,
        tracker: CostTracker,
        *,
        client: MessagesClient | None = None,
        api_key: str | None = None,
        model: str | None = None,
        max_retries: int = 3,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build the runtime.

        Args:
            tracker: Records every call and enforces the budget.
            client: An object with ``messages.create``; built from the key when ``None``.
            api_key: Overrides ``ANTHROPIC_API_KEY`` when building the client.
            model: Default model when a task gives no hint; else ``LITERATE_ANTHROPIC_MODEL`` or
                ``claude-haiku-4-5``. Model names are config, not code.
            max_retries: Retries after a rate limit, connection error, timeout or 5xx.
            backoff_seconds: First wait; doubles on each retry.
            sleep: Replaced in tests so retries do not wait.

        Raises:
            RuntimeConfigError: No client was given and no API key is available.
        """
        self._tracker = tracker
        self._model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        self._max_retries = max(0, max_retries)
        self._backoff = backoff_seconds
        self._sleep = sleep
        if client is None:
            key = api_key if api_key is not None else os.environ.get(API_KEY_ENV)
            if not key:
                raise RuntimeConfigError(
                    f"{API_KEY_ENV} is not set; cannot build the anthropic runtime"
                )
            # The adapter's loop is the only retry policy, so the SDK's own retries are off.
            # The SDK builds a client even with no key, so the check above is the one that counts.
            client = anthropic.Anthropic(api_key=key, max_retries=0)
        self._client = client

    @property
    def model(self) -> str:
        """The default model for tasks without a hint."""
        return self._model

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run the tool-use loop; always returns a result (see ``AgentResult.stop_reason``)."""
        model = task.model or self._model
        messages = list(task.messages)
        wire = _history_to_wire(messages)
        tool_params = [_api_tool(t.name, t.description, t.parameters) for t in task.tools]
        if task.output_schema is not None:
            tool_params.append(
                _api_tool(SUBMIT_TOOL, "Submit the final output.", task.output_schema)
            )
        trace: list[TraceEntry] = []
        usage = Usage()
        cost = 0.0
        digest = prompt_hash(task)
        model_seen = model
        nudged = False
        corrections = 0
        rejected: tuple[Any, str] | None = None  # the last rejected output and why

        def finish(
            stop: StopReason, output: Any = None, error: str | None = None, turns: int = 0
        ) -> AgentResult:
            return AgentResult(
                output=output,
                trace=trace,
                usage=usage,
                cost_usd=cost,
                model=model_seen,
                runtime=self.name,
                stop_reason=stop,
                error=error,
                turns=turns,
            )

        for turn in range(1, task.max_turns + 1):
            notice = last_turn_notice(task, turn)
            if notice is not None:
                messages.append(notice)
                _append_user_text(wire, notice.content)
            tokens_in_estimate = estimate_tokens(task_text(task, messages))
            try:
                estimate = self._tracker.check(model, tokens_in_estimate, task.max_output_tokens)
            except BudgetExceededError as exc:
                return finish("budget", error=str(exc), turns=turn - 1)
            if cost + estimate > task.budget_remaining_usd:
                return finish(
                    "budget",
                    error=(
                        f"call estimated at ${estimate:.4f} would take this task from ${cost:.4f} "
                        f"past its cap of ${task.budget_remaining_usd:.4f}"
                    ),
                    turns=turn - 1,
                )
            params: dict[str, Any] = {
                "model": model,
                "max_tokens": task.max_output_tokens,
                "system": task.system,
                "messages": wire,
            }
            if tool_params:
                params["tools"] = tool_params
                params["tool_choice"] = {"type": "auto"}
            try:
                response = self._create_with_retries(params)
            except anthropic.APIError as exc:
                return finish(
                    "error", error=redact_secrets(f"{type(exc).__name__}: {exc}"), turns=turn - 1
                )

            if getattr(response, "usage", None) is None:
                return finish("error", error="the API returned no usage", turns=turn)
            tokens_in, tokens_out = _usage_of(response)
            model_seen = getattr(response, "model", None) or model
            record = self._tracker.record(
                runtime=self.name,
                model=str(model_seen),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                stage=task.stage,
                prompt_hash=digest,
                protocol_version=task.protocol_version,
                # only when the response says which model ran: without that, the name recorded as
                # the model is the request's own, and a later dated answer would look like a move
                requested_model=model if getattr(response, "model", None) else None,
            )
            cost += record.usd
            usage = Usage(
                tokens_in=usage.tokens_in + tokens_in,
                tokens_out=usage.tokens_out + tokens_out,
                calls=usage.calls + 1,
            )
            stop_reason = getattr(response, "stop_reason", None)
            content = list(getattr(response, "content", None) or [])
            failed = _stop_error(stop_reason, content)
            if failed is not None:
                return finish("error", error=failed, turns=turn)

            calls, problems = _parse_tool_uses(content)
            if any(not call_id for call_id, _, _ in problems):
                return finish("error", error="tool call has no id", turns=turn)
            if calls or problems or stop_reason == "tool_use":
                if not calls and not problems:
                    return finish(
                        "error",
                        error="the API returned tool_use with no tool calls",
                        turns=turn,
                    )
                text = _text_of(content)
                messages.append(Message(role="assistant", content=text, tool_calls=calls))
                wire.append({"role": "assistant", "content": [_block_wire(b) for b in content]})
                # Answer tool_use blocks in the order the API sent them. A later request is
                # rejected if a tool_result arrives out of order or is missing.
                by_id = {call.id: call for call in calls}
                problem_by_id = {call_id: (name, error) for call_id, name, error in problems}
                submits: list[tuple[int, ToolCall]] = []  # position in ``results``, call
                results: list[ToolResult | None] = []
                for block in content:
                    if _block_type(block) != "tool_use":
                        continue
                    call_id = str(getattr(block, "id", "") or "")
                    if call_id in problem_by_id:
                        name, error = problem_by_id[call_id]
                        result = ToolResult(call_id=call_id, name=name, error=error)
                        trace.append(
                            TraceEntry(
                                turn=turn, call=ToolCall(id=call_id, name=name), result=result
                            )
                        )
                        messages.append(Message(role="tool", tool_result=result))
                        results.append(result)
                        continue
                    call = by_id.get(call_id)
                    if call is None:
                        return finish(
                            "error", error=f"tool call {call_id} could not be parsed", turns=turn
                        )
                    if call.name == SUBMIT_TOOL and task.output_schema is not None:
                        submits.append((len(results), call))
                        results.append(None)  # filled below if the submission is rejected
                        continue
                    result = _safe_call(tools, call)
                    trace.append(TraceEntry(turn=turn, call=call, result=result))
                    messages.append(Message(role="tool", tool_result=result))
                    results.append(result)
                if submits:
                    faults = [submission_problem(c.arguments, task) for _, c in submits]
                    for (_, call), fault in zip(submits, faults, strict=True):
                        if fault is None:  # the first valid submission stands
                            return finish("completed", output=call.arguments, turns=turn)
                    corrections += 1
                    if corrections > MAX_CORRECTIONS:
                        return finish(
                            "invalid_output",
                            output=submits[-1][1].arguments,
                            error=faults[-1],
                            turns=turn,
                        )
                    rejected = (submits[-1][1].arguments, str(faults[-1]))
                    for (position, call), fault in zip(submits, faults, strict=True):
                        result = ToolResult(
                            call_id=call.id, name=SUBMIT_TOOL, error=rejection(str(fault))
                        )
                        trace.append(TraceEntry(turn=turn, call=call, result=result))
                        messages.append(Message(role="tool", tool_result=result))
                        results[position] = result
                blocks = [_tool_result_block(r) for r in results if r is not None]
                wire.append({"role": "user", "content": blocks})
                continue

            text = _text_of(content)
            messages.append(Message(role="assistant", content=text))
            wire.append({"role": "assistant", "content": [_block_wire(b) for b in content]})
            if task.output_schema is None:
                if not text.strip():
                    return finish(
                        "invalid_output",
                        output=text,
                        error="the model returned an empty answer",
                        turns=turn,
                    )
                return finish("completed", output=text, turns=turn)
            parsed = _json_or_none(text)
            if parsed is not None and submission_problem(parsed, task) is None:
                return finish("completed", output=parsed, turns=turn)
            if nudged:
                return finish(
                    "invalid_output",
                    output=text,
                    error=f"the model answered in text instead of calling {SUBMIT_TOOL}",
                    turns=turn,
                )
            nudged = True
            messages.append(Message(role="user", content=NUDGE))
            wire.append({"role": "user", "content": NUDGE})
        if rejected is not None:  # the last submission was never corrected
            return finish(
                "invalid_output",
                output=rejected[0],
                error=uncorrected(rejected[1], task.max_turns),
                turns=task.max_turns,
            )
        return finish(
            "max_turns", error=f"no final output after {task.max_turns} turns", turns=task.max_turns
        )

    def _create_with_retries(self, params: dict[str, Any]) -> Any:
        """Call the API, retrying transient failures with exponential backoff.

        Raises:
            anthropic.APIError: A non-retryable error, or a retryable one after the last retry.
        """
        attempt = 0
        while True:
            try:
                return self._client.messages.create(**params)
            except anthropic.APIError as exc:
                if attempt >= self._max_retries or not _is_retryable(exc):
                    raise
                self._sleep(self._backoff * (2**attempt))
                attempt += 1


def _is_retryable(exc: anthropic.APIError) -> bool:
    if isinstance(exc, AnthropicRuntime.retryable):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and status >= 500


def _stop_error(stop_reason: Any, content: list[Any]) -> str | None:
    """Why this response cannot be used, or ``None`` when the loop may read it."""
    if stop_reason == "max_tokens":
        return "the response was cut off (stop_reason=max_tokens)"
    if stop_reason == "refusal":
        return "the response was blocked (stop_reason=refusal)"
    if stop_reason == "model_context_window_exceeded":
        return "the context window was exceeded (stop_reason=model_context_window_exceeded)"
    if stop_reason not in _NORMAL_STOPS:
        return f"unexpected stop_reason={stop_reason!r}"
    if not content:
        return "the API returned no content"
    unknown = [kind for kind in (_block_type(b) for b in content) if kind not in _PASSTHROUGH]
    if unknown:
        return f"unsupported content block {unknown[0]!r}"
    return None


def _api_tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "description": description, "input_schema": parameters}


def _history_to_wire(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert task messages to Messages API turns.

    Consecutive tool results become one ``user`` message: the API has no ``tool`` role, and every
    ``tool_use`` in an assistant turn must be answered together.
    """
    wire: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            wire.append({"role": "user", "content": list(pending)})
            pending.clear()

    for message in messages:
        if message.role == "tool":
            if message.tool_result is not None:
                pending.append(_tool_result_block(message.tool_result))
            continue
        flush()
        if message.role == "assistant" and message.tool_calls:
            content: list[dict[str, Any]] = []
            if message.content:
                content.append({"type": "text", "text": message.content})
            content.extend(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                for call in message.tool_calls
            )
            wire.append({"role": "assistant", "content": content})
        elif message.role == "assistant":
            wire.append({"role": "assistant", "content": message.content})
        else:
            wire.append({"role": "user", "content": message.content})
    flush()
    if wire and wire[0]["role"] == "assistant":
        # a first turn by the assistant is not relied on: the conversation is said to start so
        wire.insert(0, {"role": "user", "content": AGENT_FIRST_CUE})
    return wire


def _block_type(block: Any) -> str:
    return str(getattr(block, "type", "") or "")


def _block_wire(block: Any) -> dict[str, Any]:
    """One content block as the API sent it, so a later turn can echo thinking signatures."""
    if hasattr(block, "model_dump"):
        dumped = block.model_dump(mode="json", exclude_none=True)
        if isinstance(dumped, dict):
            return dumped
    kept = {
        key: getattr(block, key)
        for key in ("type", "id", "name", "input", "text", "thinking", "signature")
        if getattr(block, key, None) is not None
    }
    return kept


def _text_of(content: list[Any]) -> str:
    parts = (str(getattr(block, "text", "")) for block in content if _block_type(block) == "text")
    return "".join(parts)


def _parse_tool_uses(content: list[Any]) -> tuple[list[ToolCall], list[tuple[str, str, str]]]:
    """Split ``tool_use`` blocks into calls and ``(id, name, error)`` problems.

    A problem with an id is sent back as a ``tool_result`` so the next request stays valid. A
    block with no id cannot be answered, and the caller treats that as a failed turn.
    """
    calls: list[ToolCall] = []
    errors: list[tuple[str, str, str]] = []
    for block in content:
        if _block_type(block) != "tool_use":
            continue
        call_id = str(getattr(block, "id", "") or "")
        name = str(getattr(block, "name", "") or "")
        raw = getattr(block, "input", None)
        if not call_id:
            errors.append(("", name or "tool_use", "tool call has no id"))
            continue
        if not name:
            errors.append((call_id, "tool_use", "tool call has no name"))
            continue
        if not isinstance(raw, dict):
            errors.append((call_id, name, "tool input must be a JSON object"))
            continue
        calls.append(ToolCall(id=call_id, name=name, arguments=raw))
    return calls, errors


def _append_user_text(wire: list[dict[str, Any]], text: str) -> None:
    """Add ``text`` as user content: into the last message when it is the user's (after tool
    results, so roles keep alternating), else as a new user message."""
    if wire and wire[-1]["role"] == "user":
        content = wire[-1]["content"]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        wire[-1] = {"role": "user", "content": [*content, {"type": "text", "text": text}]}
    else:
        wire.append({"role": "user", "content": text})


def _tool_result_block(result: ToolResult) -> dict[str, Any]:
    failed = result.error is not None
    payload: Any = {"error": result.error} if failed else result.output
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return {
        "type": "tool_result",
        "tool_use_id": result.call_id,
        "content": content,
        "is_error": failed,
    }


def _usage_of(response: Any) -> tuple[int, int]:
    """Input and output tokens, with cache tokens folded in so they are never free.

    Cache reads are cheaper than input tokens and cache writes cost up to twice the input price
    (the 1-hour cache). Counting reads as input and writes double never under-charges. This
    adapter does not request prompt caching, so both are normally zero.
    """
    usage = response.usage

    def count(name: str) -> int:
        value = getattr(usage, name, 0) or 0
        return int(value)

    tokens_in = count("input_tokens") + count("cache_read_input_tokens")
    tokens_in += 2 * count("cache_creation_input_tokens")
    return tokens_in, count("output_tokens")


def _json_or_none(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _safe_call(tools: ToolExecutor, call: ToolCall) -> ToolResult:
    try:
        return tools.call(call)
    except Exception as exc:  # the agent must see the failure; the process must not die
        return ToolResult(
            call_id=call.id, name=call.name, error=redact_secrets(f"{type(exc).__name__}: {exc}")
        )
