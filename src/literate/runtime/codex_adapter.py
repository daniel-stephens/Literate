"""The ``codex`` runtime: a stage run through the Codex CLI (SPEC §3.4, backlog H5-5).

``codex exec`` runs the agent loop non-interactively. The stage's tools reach it through the stdio
MCP server of :mod:`literate.runtime.mcp_server`, started by Codex as a child process: that server
rebuilds the checkpoint's :class:`~literate.tools.registry.StageTools` from the project, checkpoint
and agent id, so the allowlist and the ``tool.call`` audit events are the same as for the
in-process runtimes, and its ``submit_output`` writes the checked output to a file this adapter
names and reads back. Codex's own shell runs in a read-only sandbox with approvals off.

Codex has no spending cap or turn limit of its own, so the budget is enforced per run: a run is
refused with no budget left, bounded by a timeout, and charged by the price table from the usage in
its JSON events (a timed-out run from the events it printed before it was killed).
``task.max_turns`` is not passed to Codex; a run that reached it without an output stops with
``max_turns``. The process runner is injectable, so tests start no process and call no model.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from literate.runtime.base import (
    SUBMIT_TOOL,
    AgentResult,
    AgentTask,
    ToolCall,
    ToolExecutor,
    ToolResult,
    TraceEntry,
    Usage,
    prompt_hash,
    redact_secrets,
    submission_problem,
    transcript,
)
from literate.runtime.cost import CostTracker
from literate.runtime.mcp_server import rejected_path
from literate.tools.registry import StageTools

NAME = "codex"
DEFAULT_MODEL = "gpt-5-mini"
SERVER = "literate"
DEFAULT_TIMEOUT_S = 600.0
SUBMIT_HINT = (
    f"\n\nUse only the tools of the `{SERVER}` MCP server. When you are done, call its "
    f"`{SUBMIT_TOOL}` tool once with the final output; its parameters are the output schema."
)

Runner = Callable[[Sequence[str], str, float], tuple[int, str, str]]
"""Runs ``argv`` with ``stdin`` text and a timeout in seconds: ``(returncode, stdout, stderr)``.

Raises :class:`subprocess.TimeoutExpired` on timeout (its ``output`` is the stdout so far) and
:class:`FileNotFoundError` when the binary is missing, as :func:`subprocess.run` does."""


DRAIN_S = 5.0
"""How long the output is read after the group is killed on a timeout: a process that left the
group but holds the pipes must not hang the run."""


def run_process(argv: Sequence[str], stdin: str, timeout: float) -> tuple[int, str, str]:
    """The default :data:`Runner`: ``stdin`` piped, output captured, its own process group.

    The group is killed on every way out (a normal exit, a timeout, an interrupt), so the MCP
    server Codex started cannot outlive it and keep writing to the project. On a timeout
    :class:`subprocess.TimeoutExpired` carries the stdout so far, read for at most
    :data:`DRAIN_S` after the kill.
    """
    process = subprocess.Popen(
        list(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        try:
            stdout, stderr = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_group(process)
            try:
                stdout, _ = process.communicate(timeout=DRAIN_S)
            except subprocess.TimeoutExpired as drained:  # a process outside the group holds a pipe
                stdout = _decoded(drained.output)
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()
                process.wait()
            raise subprocess.TimeoutExpired(process.args, timeout, output=stdout) from exc
        return process.returncode, stdout, stderr
    finally:
        _kill_group(process)
        if process.poll() is None:  # an interrupt: reap Codex, no zombie
            process.wait()


def _kill_group(process: subprocess.Popen[str]) -> None:
    # After a normal exit the leader is reaped; its pgid could in principle be reused once the
    # group is empty, but a new session leader's pid would have to collide in that instant, and
    # an empty group is the common case (ProcessLookupError). macOS answers EPERM when only
    # zombies are left in the group (or, if the pgid was reused, for another user's process), so
    # EPERM is suppressed; if the leader is somehow still running, it is then killed directly.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    # after a successful killpg the SIGKILL may not have landed yet, so this can be a second
    # SIGKILL to the leader: harmless (send_signal skips a reaped process; errors are suppressed)
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()


def codex_argv(binary: str, model: str, server_argv: Sequence[str]) -> list[str]:
    """The ``codex exec`` command line: the one place its flags are written down.

    The prompt goes on stdin (``-``): a stage prompt with paper text can exceed the argument limit.
    """
    return [
        binary,
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-c",
        'approval_policy="never"',
        "-m",
        model,
        "-c",
        f"mcp_servers.{SERVER}.command={json.dumps(server_argv[0])}",
        "-c",
        f"mcp_servers.{SERVER}.args={json.dumps(list(server_argv[1:]))}",
        "-",
    ]


class CodexRuntime:
    """Runs an :class:`AgentTask` through ``codex exec`` with the stage's MCP server."""

    name = NAME

    def __init__(
        self,
        tracker: CostTracker,
        *,
        model: str | None = None,
        binary: str = "codex",
        runner: Runner | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        """Build the runtime.

        Args:
            tracker: Enforces the budget and records the run's cost.
            model: Default model when a task gives no hint.
            binary: The Codex CLI to run.
            runner: Starts the process (:func:`run_process` when ``None``).
            timeout_s: How long one run may take before it is killed.
        """
        self._tracker = tracker
        self._model = model or DEFAULT_MODEL
        self._binary = binary
        self._runner = runner or run_process
        self._timeout = timeout_s

    @property
    def model(self) -> str:
        """The default model for tasks without a hint."""
        return self._model

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        """Run ``task`` to an :class:`AgentResult`; every failure is a result, never a raise."""
        model = task.model or self._model
        if not isinstance(tools, StageTools):
            return self._result(
                model,
                "error",
                error="the codex runtime needs the stage's StageTools: its MCP server "
                "rebuilds them in its own process",
            )
        if min(task.budget_remaining_usd, self._tracker.remaining()) <= 0:
            return self._result(model, "budget", error="no budget left for this run")
        schema = task.output_schema or {"type": "object"}
        with tempfile.TemporaryDirectory(prefix="literate-codex-") as scratch:
            schema_file = Path(scratch) / "schema.json"
            output_file = Path(scratch) / "output.json"
            schema_file.write_text(json.dumps(schema), encoding="utf-8")
            rules = []
            if task.output_rules is not None:
                rules_file = Path(scratch) / "rules.json"
                rules_file.write_text(json.dumps(task.output_rules), encoding="utf-8")
                rules = ["--rules", str(rules_file)]
            context = tools.context
            withheld = []
            if context.withheld:  # the server rebuilds the tools: without this it would give all
                withheld_file = Path(scratch) / "withheld.json"
                withheld_file.write_text(json.dumps(sorted(context.withheld)), encoding="utf-8")
                withheld = ["--withheld", str(withheld_file)]
            server_argv = [
                sys.executable,
                "-m",
                "literate.runtime.mcp_server",
                "--project",
                context.store.location,
                "--checkpoint",
                context.checkpoint,
                "--by",
                context.by,
                "--schema",
                str(schema_file),
                "--output",
                str(output_file),
                *rules,
                *withheld,
            ]
            argv = codex_argv(self._binary, model, server_argv)
            try:
                code, stdout, stderr = self._runner(argv, _prompt(task), self._timeout)
            except subprocess.TimeoutExpired as exc:
                events = _events(_decoded(exc.output))
                usage = _usage(events)
                return self._result(
                    model,
                    "error",
                    error=f"codex did not finish within {self._timeout:g}s; charged for the "
                    f"{usage.calls} turn(s) it reported before it was stopped",
                    trace=_trace(events),
                    usage=usage,
                    cost=self._charge(task, model, usage),
                    turns=_turns(events),
                )
            except FileNotFoundError:
                return self._result(
                    model, "error", error=f"the Codex CLI {self._binary!r} was not found"
                )
            except Exception as exc:  # a failure to start is a recorded error
                return self._result(
                    model, "error", error=redact_secrets(f"{type(exc).__name__}: {exc}")
                )
            events = _events(stdout)
            usage, trace, turns = _usage(events), _trace(events), _turns(events)
            cost = self._charge(task, model, usage)
            common: dict[str, Any] = {"trace": trace, "usage": usage, "cost": cost, "turns": turns}
            if code != 0:
                detail = (stderr.strip() or _error_text(events) or "no output")[-2000:]
                return self._result(
                    model,
                    "error",
                    error=redact_secrets(f"codex exited with {code}: {detail}"),
                    **common,
                )
            if not output_file.exists():
                rejected = rejected_path(output_file)
                if rejected.exists():  # every submission failed the schema
                    reason = rejected.read_text(encoding="utf-8")
                    return self._result(model, "invalid_output", error=reason, **common)
                if turns >= task.max_turns:
                    return self._result(
                        model, "max_turns", error=f"{turns} turns without output", **common
                    )
                return self._result(
                    model, "invalid_output", error=f"no {SUBMIT_TOOL} call", **common
                )
            try:
                output = json.loads(output_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                return self._result(
                    model, "invalid_output", error=f"the output file is unreadable: {exc}", **common
                )
        problem = submission_problem(output, task)
        if problem is not None:
            return self._result(model, "invalid_output", output=output, error=problem, **common)
        return self._result(model, "completed", output=output, **common)

    def _charge(self, task: AgentTask, model: str, usage: Usage) -> float:
        record = self._tracker.record(
            runtime=NAME,
            model=model,
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            stage=task.stage,
            prompt_hash=prompt_hash(task),
            protocol_version=task.protocol_version,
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


def _prompt(task: AgentTask) -> str:
    """The system prompt, the messages and the submit hint, as one prompt."""
    return "\n\n".join(
        part for part in (task.system + SUBMIT_HINT, transcript(task.messages)) if part
    )


def _decoded(output: str | bytes | None) -> str:
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output or ""


def _events(stdout: str) -> list[dict[str, Any]]:
    """The JSON events, one per line; anything else Codex printed is skipped."""
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _usage(events: list[dict[str, Any]]) -> Usage:
    tokens_in = tokens_out = calls = 0
    for event in events:
        if event.get("type") != "turn.completed":
            continue
        raw = event.get("usage")
        if not isinstance(raw, dict):
            continue
        tokens_in += int(raw.get("input_tokens", 0) or 0)
        tokens_out += int(raw.get("output_tokens", 0) or 0)
        calls += 1
    return Usage(tokens_in=tokens_in, tokens_out=tokens_out, calls=calls)


STEP_ITEMS = ("mcp_tool_call", "command_execution", "web_search", "file_change")
"""Codex items that are an agent step: a tool call of some kind."""


def _turns(events: list[dict[str, Any]]) -> int:
    """The agent's steps: its tool calls, or its turns when there are more of those.

    ``turn.completed`` comes once per prompt in ``codex exec``, not once per model step, so the
    tool-call items are the closer match to the in-process runtimes' turns (unverified against an
    installed CLI; see DECISIONS)."""
    turns = sum(1 for e in events if e.get("type") == "turn.completed")
    steps = sum(
        1
        for e in events
        if e.get("type") == "item.completed"
        and isinstance(e.get("item"), dict)
        and e["item"].get("type") in STEP_ITEMS
    )
    return max(turns, steps)


def _trace(events: list[dict[str, Any]]) -> list[TraceEntry]:
    """The ``literate`` server's tool calls, ``submit_output`` included, in order."""
    trace: list[TraceEntry] = []
    for event in events:
        item = event.get("item")
        if event.get("type") != "item.completed" or not isinstance(item, dict):
            continue
        if item.get("type") != "mcp_tool_call" or item.get("server") != SERVER:
            continue
        name = str(item.get("tool") or "unknown")
        arguments = item.get("arguments")
        call = ToolCall(
            id=str(item.get("id") or f"codex-{len(trace) + 1}"),
            name=name,
            arguments=arguments if isinstance(arguments, dict) else {},
        )
        error = item.get("error")
        failed = item.get("status") == "failed" or error is not None
        result = ToolResult(
            call_id=call.id,
            name=name,
            output=None if failed else item.get("result"),
            error=redact_secrets(_text_of(error) or "the tool call failed") if failed else None,
        )
        trace.append(TraceEntry(turn=len(trace) + 1, call=call, result=result))
    return trace


def _error_text(events: list[dict[str, Any]]) -> str:
    """The last error Codex reported in its events, if any."""
    for event in reversed(events):
        if event.get("type") in ("error", "turn.failed"):
            return _text_of(event.get("error") or event.get("message"))
    return ""


def _text_of(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("message") or json.dumps(value))
    return "" if value is None else str(value)
