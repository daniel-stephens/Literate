"""The ``openai`` runtime: Chat Completions with function tools, the harness's default backend.

Ported in spirit from the prototype's ``agents/services/llm_service.py`` (``OpenAIClient``), which
called ``chat.completions.create`` with ``tools`` and ``tool_choice="auto"``; here the call sits
inside the same tool-use loop the fake runtime runs, with retries, usage accounting and budget
checks.

The final output is requested through a synthetic ``submit_output`` tool whose parameters are the
task's output schema, so the loop is uniform: a turn either calls tools, submits the output, or
answers in text (which is the output only when no schema was asked for).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Protocol

import httpx2
import openai

from literate.runtime.base import (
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
from literate.runtime.listen import Listener, current_listener, partial_field

API_KEY_ENV = "OPENAI_API_KEY"
MODEL_ENV = "LITERATE_OPENAI_MODEL"
DEFAULT_MODEL = "gpt-4o-mini"
NUDGE = (
    f"Your final answer must be submitted by calling the `{SUBMIT_TOOL}` tool with the fields the "
    "schema requires. Call it now."
)


class ChatClient(Protocol):
    """The slice of the OpenAI client the adapter uses; tests supply an in-memory stand-in."""

    @property
    def chat(self) -> Any: ...


class OpenAIRuntime:
    """Runs an :class:`AgentTask` through the OpenAI Chat Completions API."""

    name = "openai"
    retryable = (
        openai.RateLimitError,
        openai.APIConnectionError,
        openai.APITimeoutError,
        openai.InternalServerError,
    )

    def __init__(
        self,
        tracker: CostTracker,
        *,
        client: ChatClient | None = None,
        api_key: str | None = None,
        model: str | None = None,
        max_retries: int = 3,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build the runtime.

        Args:
            tracker: Records every call and enforces the budget.
            client: An object with ``chat.completions.create``; built from the key when ``None``.
            api_key: Overrides ``OPENAI_API_KEY`` when building the client.
            model: Default model when a task gives no hint; else ``LITERATE_OPENAI_MODEL`` or
                ``gpt-4o-mini``. Model names are config, not code.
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
            key = api_key or os.environ.get(API_KEY_ENV)
            if not key:
                raise RuntimeConfigError(
                    f"{API_KEY_ENV} is not set; cannot build the openai runtime"
                )
            # The adapter's loop is the only retry policy, so the SDK's own retries are off.
            client = openai.OpenAI(api_key=key, max_retries=0)
        self._client = client

    @property
    def model(self) -> str:
        """The default model for tasks without a hint."""
        return self._model

    # ---- the loop --------------------------------------------------------------------------------

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run the tool-use loop; always returns a result (see ``AgentResult.stop_reason``)."""
        model = task.model or self._model
        messages = list(task.messages)
        wire: list[dict[str, Any]] = [{"role": "system", "content": task.system}]
        wire.extend(_to_wire(m) for m in messages)
        tool_params = [_function_tool(t.name, t.description, t.parameters) for t in task.tools]
        if task.output_schema is not None:
            tool_params.append(
                _function_tool(SUBMIT_TOOL, "Submit the final output.", task.output_schema)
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
                wire.append({"role": "user", "content": notice.content})
            tokens_in_estimate = estimate_tokens(task_text(task, messages))
            try:
                estimate = self._tracker.check(
                    model, tokens_in_estimate, task.max_output_tokens, runtime=self.name
                )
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
                "messages": wire,
                "max_completion_tokens": task.max_output_tokens,
            }
            if tool_params:
                params["tools"] = tool_params
                params["tool_choice"] = "auto"
            if task.seed is not None:
                params["seed"] = task.seed
            try:
                response = self._create_with_retries(params)
            except openai.APIError as exc:
                return finish(
                    "error", error=redact_secrets(f"{type(exc).__name__}: {exc}"), turns=turn - 1
                )

            tokens_in, tokens_out = _usage_of(response)
            model_seen = getattr(response, "model", None) or model
            record = self._tracker.record(
                runtime=self.name,
                model=model_seen,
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
            if not response.choices:
                return finish("error", error="the API returned no choices", turns=turn)
            choice = response.choices[0]
            reply = choice.message
            if choice.finish_reason == "length":
                return finish(
                    "error", error="the response was cut off (finish_reason=length)", turns=turn
                )
            if choice.finish_reason == "content_filter":
                return finish(
                    "error",
                    error="the response was blocked (finish_reason=content_filter)",
                    turns=turn,
                )

            calls, parse_errors = _tool_calls_of(reply)
            if calls or parse_errors:
                assistant = Message(role="assistant", content=reply.content or "", tool_calls=calls)
                messages.append(assistant)
                wire.append(_assistant_wire(reply.content, reply.tool_calls))
                submits: list[ToolCall] = []
                for call in calls:
                    if call.name == SUBMIT_TOOL and task.output_schema is not None:
                        submits.append(call)
                        continue
                    result = _safe_call(tools, call)
                    trace.append(TraceEntry(turn=turn, call=call, result=result))
                    messages.append(Message(role="tool", tool_result=result))
                    wire.append(_tool_wire(result))
                for call_id, name, error, echoed in parse_errors:
                    result = ToolResult(call_id=call_id, name=name, error=error)
                    trace.append(
                        TraceEntry(turn=turn, call=ToolCall(id=call_id, name=name), result=result)
                    )
                    messages.append(Message(role="tool", tool_result=result))
                    if echoed:  # the API only accepts a tool message for a call it was shown
                        wire.append(_tool_wire(result))
                if submits:
                    problems = [submission_problem(c.arguments, task) for c in submits]
                    for call, problem in zip(submits, problems, strict=True):
                        if problem is None:  # the first valid submission stands
                            return finish("completed", output=call.arguments, turns=turn)
                    corrections += 1
                    if corrections > MAX_CORRECTIONS:
                        return finish(
                            "invalid_output",
                            output=submits[-1].arguments,
                            error=problems[-1],
                            turns=turn,
                        )
                    rejected = (submits[-1].arguments, str(problems[-1]))
                    for call, problem in zip(submits, problems, strict=True):
                        result = ToolResult(
                            call_id=call.id, name=SUBMIT_TOOL, error=rejection(str(problem))
                        )
                        trace.append(TraceEntry(turn=turn, call=call, result=result))
                        messages.append(Message(role="tool", tool_result=result))
                        wire.append(_tool_wire(result))
                continue

            text = reply.content or ""
            messages.append(Message(role="assistant", content=text))
            wire.append({"role": "assistant", "content": text})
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

    # ---- retries ---------------------------------------------------------------------------------

    def _create_with_retries(self, params: dict[str, Any]) -> Any:
        """Call the API, retrying transient failures with exponential backoff.

        Raises:
            openai.APIError: A non-retryable error, or a retryable one after the last retry.
        """
        attempt = 0
        listener = current_listener()
        while True:
            try:
                if listener is not None:  # someone reads the reply as it is written (#1088)
                    return self._streamed(params, listener)
                return self._client.chat.completions.create(**params)
            except openai.APIError as exc:
                if attempt >= self._max_retries or not _is_retryable(exc):
                    raise
                self._sleep(self._backoff * (2**attempt))
                attempt += 1

    def _streamed(self, params: dict[str, Any], listener: Listener) -> Any:
        """Make the call streamed, tell ``listener`` the ``submit_output`` field as it grows, and
        return the chunks put together in the shape of a non-streamed response (#1088).

        A server that refuses the streamed request (400 or 422: some OpenAI-compatible servers do
        not take ``stream_options``) gets the call unstreamed, as before. A stream that breaks, or
        ends without a ``finish_reason``, raises a connection error, which is retried; the retry's
        text starts again from the beginning, and the listener hears it from there.

        Raises:
            openai.APIError: The call failed, as the unstreamed call would.
        """
        try:
            stream = self._client.chat.completions.create(
                **params, stream=True, stream_options={"include_usage": True}
            )
        except (openai.BadRequestError, openai.UnprocessableEntityError):
            return self._client.chat.completions.create(**params)
        try:
            return self._gather(stream, listener)
        except openai.APIError:
            raise
        except Exception as exc:  # a transport error while reading the chunks
            raise _broken(f"the stream broke: {type(exc).__name__}: {exc}") from exc

    def _gather(self, stream: Any, listener: Listener) -> Any:
        """The chunks of ``stream`` put together; see :meth:`_streamed`."""
        content: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        finish: str | None = None
        model: str | None = None
        usage: Any = None
        heard: str | None = None
        for chunk in stream:
            model = getattr(chunk, "model", None) or model
            usage = getattr(chunk, "usage", None) or usage
            for choice in getattr(chunk, "choices", None) or []:
                finish = getattr(choice, "finish_reason", None) or finish
                delta = choice.delta
                if getattr(delta, "content", None):
                    content.append(delta.content)
                for part in getattr(delta, "tool_calls", None) or []:
                    call = calls.setdefault(part.index, {"id": "", "name": "", "arguments": ""})
                    if getattr(part, "id", None):
                        call["id"] = part.id
                    function = getattr(part, "function", None)
                    if function is not None:
                        call["name"] += getattr(function, "name", None) or ""
                        call["arguments"] += getattr(function, "arguments", None) or ""
                    if call["name"] == SUBMIT_TOOL:
                        text = partial_field(call["arguments"], listener.field)
                        if text is not None and text != heard:
                            heard = text
                            listener.hear(text)
        tool_calls = [
            SimpleNamespace(
                id=c["id"],
                type="function",
                function=SimpleNamespace(name=c["name"], arguments=c["arguments"]),
            )
            for _, c in sorted(calls.items())
        ]
        if finish is None:  # cut off: not a whole answer, and its usage was never sent
            raise _broken("the stream ended before the answer was complete")
        message = SimpleNamespace(content="".join(content) or None, tool_calls=tool_calls or None)
        choices = [SimpleNamespace(message=message, finish_reason=finish)]
        return SimpleNamespace(model=model, usage=usage, choices=choices)


def _broken(message: str) -> openai.APIConnectionError:
    """A broken stream, as the connection error the retries already cover (#1088)."""
    return openai.APIConnectionError(
        message=message, request=httpx2.Request("POST", "https://api.invalid/chat/completions")
    )


def _is_retryable(exc: openai.APIError) -> bool:
    if isinstance(exc, OpenAIRuntime.retryable):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and status >= 500


# ---- wire format helpers -------------------------------------------------------------------------


def _function_tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


def _to_wire(message: Message) -> dict[str, Any]:
    if message.role == "tool" and message.tool_result is not None:
        return _tool_wire(message.tool_result)
    if message.role == "assistant" and message.tool_calls:
        return {
            "role": "assistant",
            "content": message.content or None,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                }
                for c in message.tool_calls
            ],
        }
    return {"role": message.role, "content": message.content}


def _assistant_wire(content: str | None, tool_calls: Any) -> dict[str, Any]:
    calls = [
        {
            "id": c.id,
            "type": "function",
            "function": {"name": c.function.name, "arguments": c.function.arguments},
        }
        for c in (tool_calls or [])
        if getattr(c, "type", "function") == "function"
    ]
    if not calls:  # the API requires content unless tool_calls is non-empty
        return {"role": "assistant", "content": content or ""}
    return {"role": "assistant", "content": content, "tool_calls": calls}


def _tool_wire(result: ToolResult) -> dict[str, Any]:
    content = {"error": result.error} if result.error is not None else result.output
    return {
        "role": "tool",
        "tool_call_id": result.call_id,
        "content": content if isinstance(content, str) else json.dumps(content),
    }


def _tool_calls_of(reply: Any) -> tuple[list[ToolCall], list[tuple[str, str, str, bool]]]:
    """Split the reply's tool calls into parsed calls and ``(id, name, error, echoed)`` tuples.

    ``echoed`` says whether the call is sent back to the API in the assistant message (function
    calls are; unsupported call types are dropped, so no ``tool`` message may follow them either).
    """
    calls: list[ToolCall] = []
    errors: list[tuple[str, str, str, bool]] = []
    for raw in reply.tool_calls or []:
        kind = getattr(raw, "type", "function")
        if kind != "function":
            errors.append((raw.id, str(kind), f"unsupported tool call type {kind!r}", False))
            continue
        name = raw.function.name
        try:
            arguments = json.loads(raw.function.arguments or "{}")
        except json.JSONDecodeError as exc:
            errors.append((raw.id, name, f"tool arguments are not valid JSON: {exc}", True))
            continue
        if not isinstance(arguments, dict):
            errors.append((raw.id, name, "tool arguments must be a JSON object", True))
            continue
        calls.append(ToolCall(id=raw.id, name=name, arguments=arguments))
    return calls, errors


def _usage_of(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0
    return int(getattr(usage, "prompt_tokens", 0) or 0), int(
        getattr(usage, "completion_tokens", 0) or 0
    )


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
