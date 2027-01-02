"""The ``fake`` runtime: scripted turns through the real tool-use loop, for tests (SPEC §3.4).

A script is a list of :class:`FakeTurn` (or a callable that produces the next turn from the
messages so far). Each turn is one of: tool calls, which are executed through the
:class:`ToolExecutor` and fed back as ``tool`` messages; a final ``output``, validated against the
task's schema; or an ``error``, standing in for an API failure. An output that fails the schema is
answered with a rejected ``submit_output`` result, as the real runtimes do, when the script has a
later turn and corrections remain (``MAX_CORRECTIONS``); otherwise it is ``invalid_output``. Every
turn is charged through the :class:`CostTracker` like a real call, so stage tests can exercise the
budget path with no network.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from pydantic import Field, model_validator

from literate.runtime.base import (
    MAX_CORRECTIONS,
    SUBMIT_TOOL,
    AgentResult,
    AgentTask,
    Message,
    RuntimeModel,
    StopReason,
    ToolCall,
    ToolExecutor,
    ToolResult,
    TraceEntry,
    Usage,
    estimate_tokens,
    last_turn_notice,
    prompt_hash,
    rejection,
    submission_problem,
    task_text,
    uncorrected,
)
from literate.runtime.cost import BudgetExceededError, CostTracker
from literate.runtime.listen import current_listener

DEFAULT_MODEL = "fake-1"


class FakeTurn(RuntimeModel):
    """What the fake model 'says' on one turn: exactly one of tool calls, an output, or an error."""

    tool_calls: list[ToolCall] = Field(default_factory=list)
    output: Any = None
    has_output: bool = False
    """Set when ``output`` is the final answer, so ``None`` or ``{}`` can be deliberate outputs."""
    error: str | None = None
    tokens_in: int = Field(default=100, ge=0)
    tokens_out: int = Field(default=50, ge=0)

    @model_validator(mode="after")
    def _at_most_one_kind(self) -> FakeTurn:
        kinds = sum([bool(self.tool_calls), self.has_output, self.error is not None])
        if kinds > 1:
            raise ValueError("a FakeTurn is tool calls, or an output, or an error, not several")
        return self

    @classmethod
    def calls(cls, *calls: ToolCall, **kw: Any) -> FakeTurn:
        """A turn that requests tool calls."""
        return cls(tool_calls=list(calls), **kw)

    @classmethod
    def final(cls, output: Any, **kw: Any) -> FakeTurn:
        """A turn that ends the run with ``output``."""
        return cls(output=output, has_output=True, **kw)

    @classmethod
    def failure(cls, error: str, **kw: Any) -> FakeTurn:
        """A turn where the 'API' fails."""
        return cls(error=error, **kw)


Script = Sequence[FakeTurn] | Callable[[list[Message]], FakeTurn | None]
"""A list of turns, or a callable giving the next turn (``None`` when the script has no more)."""


class FakeRuntime:
    """Plays a script through the tool-use loop and returns an :class:`AgentResult`."""

    name = "fake"

    def __init__(
        self,
        script: Script,
        tracker: CostTracker,
        model: str = DEFAULT_MODEL,
    ) -> None:
        self._script = script
        self._tracker = tracker
        self._model = model
        self.tasks: list[AgentTask] = []
        """Every task this runtime was asked to run, for assertions in tests."""

    def _next_turn(self, index: int, messages: list[Message]) -> FakeTurn | None:
        if callable(self._script):
            return self._script(messages)
        return self._script[index] if index < len(self._script) else None

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run the scripted turns; see the module docstring for what each turn does."""
        self.tasks.append(task)
        model = task.model or self._model
        messages = list(task.messages)
        trace: list[TraceEntry] = []
        usage = Usage()
        cost = 0.0
        digest = prompt_hash(task)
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
                model=model,
                runtime=self.name,
                stop_reason=stop,
                error=error,
                turns=turns,
            )

        for turn_number in range(1, task.max_turns + 1):
            notice = last_turn_notice(task, turn_number)
            if notice is not None:
                messages.append(notice)
            turn = self._next_turn(turn_number - 1, messages)
            if turn is None:
                if rejected is not None:  # the script stopped before correcting it
                    return finish(
                        "invalid_output",
                        output=rejected[0],
                        error=rejected[1],
                        turns=turn_number - 1,
                    )
                return finish(
                    "error", error="the fake script ran out of turns", turns=turn_number - 1
                )
            # Estimate from everything the model would see now, tool results included (the prompt
            # grows every turn), against the run-wide budget and then the task's own cap.
            tokens_in_estimate = estimate_tokens(task_text(task, messages))
            try:
                estimate = self._tracker.check(model, tokens_in_estimate, task.max_output_tokens)
            except BudgetExceededError as exc:
                return finish("budget", error=str(exc), turns=turn_number - 1)
            if cost + estimate > task.budget_remaining_usd:
                return finish(
                    "budget",
                    error=(
                        f"call estimated at ${estimate:.4f} would take this task from ${cost:.4f} "
                        f"past its cap of ${task.budget_remaining_usd:.4f}"
                    ),
                    turns=turn_number - 1,
                )
            record = self._tracker.record(
                runtime=self.name,
                model=model,
                tokens_in=turn.tokens_in,
                tokens_out=turn.tokens_out,
                stage=task.stage,
                prompt_hash=digest,
                protocol_version=task.protocol_version,
            )
            cost += record.usd
            usage = Usage(
                tokens_in=usage.tokens_in + turn.tokens_in,
                tokens_out=usage.tokens_out + turn.tokens_out,
                calls=usage.calls + 1,
            )
            if turn.error is not None:
                return finish("error", error=turn.error, turns=turn_number)
            if turn.tool_calls:
                messages.append(Message(role="assistant", tool_calls=turn.tool_calls))
                for call in turn.tool_calls:
                    result = _safe_call(tools, call)
                    trace.append(TraceEntry(turn=turn_number, call=call, result=result))
                    messages.append(Message(role="tool", tool_result=result))
                continue
            if turn.has_output:
                problem = submission_problem(turn.output, task)
                if problem is not None:
                    corrections += 1
                    more = callable(self._script) or turn_number < len(self._script)
                    if corrections > MAX_CORRECTIONS or not more:
                        return finish(
                            "invalid_output", output=turn.output, error=problem, turns=turn_number
                        )
                    arguments = turn.output if isinstance(turn.output, dict) else {}
                    call = ToolCall(
                        id=f"fake-submit-{turn_number}", name=SUBMIT_TOOL, arguments=arguments
                    )
                    result = ToolResult(call_id=call.id, name=SUBMIT_TOOL, error=rejection(problem))
                    rejected = (turn.output, problem)
                    messages.append(Message(role="assistant", tool_calls=[call]))
                    messages.append(Message(role="tool", tool_result=result))
                    trace.append(TraceEntry(turn=turn_number, call=call, result=result))
                    continue
                _tell_listener(turn.output)
                return finish("completed", output=turn.output, turns=turn_number)
            return finish(
                "error", error="the fake turn had no tool calls, output or error", turns=turn_number
            )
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


def _safe_call(tools: ToolExecutor, call: ToolCall) -> ToolResult:
    """Run a tool call; an exception from the executor becomes an error result, never a crash."""
    try:
        return tools.call(call)
    except Exception as exc:  # the agent must see the failure; the process must not die
        return ToolResult(call_id=call.id, name=call.name, error=f"{type(exc).__name__}: {exc}")


def _tell_listener(output: Any) -> None:
    """Give a listener the accepted output's field in two steps, as a streaming runtime would, so
    the streaming path is testable without a network (#1088)."""
    listener = current_listener()
    if listener is None or not isinstance(output, dict):
        return
    text = output.get(listener.field)
    if isinstance(text, str) and text:
        listener.hear(text[: len(text) // 2])
        listener.hear(text)
