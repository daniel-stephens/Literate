"""The codex runtime with a fake process runner: no CLI, no model, no network (issue H5-5c)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from literate.core.flow import ProjectFlow
from literate.runtime.base import SUBMIT_TOOL, AgentTask, Message, ToolCall, ToolResult
from literate.runtime.codex_adapter import CodexRuntime, run_process
from literate.runtime.cost import CostTracker
from literate.runtime.mcp_server import rejected_path, server_from_args
from literate.runtime.select import RUNTIME_NAMES, make_runtime
from literate.tools import default_registry
from literate.tools.registry import StageTools, ToolContext
from tests.stages.test_filter import _to_filter

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["yes", "no"]}},
    "required": ["verdict"],
    "additionalProperties": False,
}
LEAKY = "401 for key sk-proj-abcd1234****WXYZ"


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "codex", "Codex", "scoping")
    _to_filter(flow)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _tools(flow: ProjectFlow) -> StageTools:
    context = ToolContext(
        store=flow.store,
        checkpoint="filter",
        protocol_version=flow.store.meta.protocol_version,
        by="filter-agent",
    )
    return StageTools(default_registry(), context)


def _task(**overrides: Any) -> AgentTask:
    values: dict[str, Any] = {
        "system": "You screen papers.",
        "messages": [Message(role="user", content="Screen p-1.")],
        "output_schema": SCHEMA,
        "budget_remaining_usd": 1.0,
        "stage": "filter",
        "model": "gpt-5-mini",
    }
    values.update(overrides)
    return AgentTask(**values)


def _server_argv(argv: Sequence[str]) -> list[str]:
    """The MCP server command line from the ``-c mcp_servers.literate.*`` settings."""
    settings = dict(
        argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "-c" and "=" in argv[i + 1]
    )
    command = json.loads(settings["mcp_servers.literate.command"])
    return [command, *json.loads(settings["mcp_servers.literate.args"])]


def _option(argv: Sequence[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def _turn(tokens_in: int = 100, tokens_out: int = 20) -> str:
    usage = {"input_tokens": tokens_in, "cached_input_tokens": 0, "output_tokens": tokens_out}
    return json.dumps({"type": "turn.completed", "usage": usage})


def _item(tool: str, arguments: dict[str, Any], **extra: Any) -> str:
    item = {"id": f"item_{tool}", "type": "mcp_tool_call", "server": "literate", "tool": tool}
    item.update(arguments=arguments, status="completed", **extra)
    return json.dumps({"type": "item.completed", "item": item})


class Runner:
    """Records the command; ``act`` plays Codex (it may write the output file)."""

    def __init__(self, act: Callable[[list[str]], tuple[int, str, str]]) -> None:
        self.act = act
        self.argv: list[str] = []
        self.timeout = 0.0
        self.stdin = ""
        self.files: list[Path] = []

    def __call__(self, argv: Sequence[str], stdin: str, timeout: float) -> tuple[int, str, str]:
        self.argv, self.stdin, self.timeout = list(argv), stdin, timeout
        server = _server_argv(argv)
        self.files = [Path(_option(server, "--schema")), Path(_option(server, "--output"))]
        return self.act(self.argv)


def _writes(output: Any, *lines: str) -> Callable[[list[str]], tuple[int, str, str]]:
    def act(argv: list[str]) -> tuple[int, str, str]:
        target = Path(_option(_server_argv(argv), "--output"))
        target.write_text(output if isinstance(output, str) else json.dumps(output))
        return 0, "\n".join(lines) + "\n", ""

    return act


def test_the_command_line_and_the_server_it_starts(flow: ProjectFlow, tracker: CostTracker) -> None:
    runner = Runner(_writes({"verdict": "yes"}, _turn()))
    result = CodexRuntime(tracker, runner=runner, timeout_s=30).run(_task(), _tools(flow))
    argv = runner.argv
    assert argv[:2] == ["codex", "exec"]
    assert {"--json", "--skip-git-repo-check"} <= set(argv)
    assert _option(argv, "--sandbox") == "read-only"
    assert 'approval_policy="never"' in argv
    assert _option(argv, "-m") == "gpt-5-mini"
    assert runner.timeout == 30
    server = _server_argv(argv)
    assert server[:3] == [sys.executable, "-m", "literate.runtime.mcp_server"]
    assert _option(server, "--project") == str(flow.store.path)
    assert _option(server, "--checkpoint") == "filter"
    assert _option(server, "--by") == "filter-agent"
    assert result.ok and result.output == {"verdict": "yes"}
    assert argv[-1] == "-"  # the prompt comes on stdin
    prompt = runner.stdin
    assert prompt.startswith("You screen papers.") and SUBMIT_TOOL in prompt
    assert prompt.endswith("Screen p-1.")


def test_end_to_end_through_the_real_server(flow: ProjectFlow, tracker: CostTracker) -> None:
    """The fake Codex drives the actual MCP server the command line names, in memory."""

    def act(argv: list[str]) -> tuple[int, str, str]:
        server_argv = _server_argv(argv)
        assert json.loads(Path(_option(server_argv, "--schema")).read_text()) == SCHEMA
        server = server_from_args(server_argv[3:])

        async def drive() -> Any:
            async with create_connected_server_and_client_session(server) as client:
                listed = await client.call_tool("list_papers", {})
                await client.call_tool(SUBMIT_TOOL, {"verdict": "no"})
                return listed

        listed = anyio.run(drive)
        events = [
            json.dumps({"type": "thread.started", "thread_id": "t-1"}),
            _item("list_papers", {}, result={"content": listed.model_dump()["content"]}),
            _item(SUBMIT_TOOL, {"verdict": "no"}, result="submitted"),
            _turn(1000, 50),
            _turn(500, 10),
        ]
        return 0, "codex banner\n" + "\n".join(events) + "\n", ""

    result = CodexRuntime(tracker, runner=Runner(act)).run(_task(), _tools(flow))
    assert result.ok and result.output == {"verdict": "no"}
    assert [e.call.name for e in result.trace] == ["list_papers", SUBMIT_TOOL]
    assert result.trace[0].result.error is None
    assert (result.usage.tokens_in, result.usage.tokens_out, result.usage.calls) == (1500, 60, 2)
    assert result.turns == 2
    assert result.cost_usd == pytest.approx(tracker.cost_of("gpt-5-mini", 1500, 60))
    assert tracker.spent_usd == pytest.approx(result.cost_usd)
    (event,) = [e for e in flow.store.read("events") if e.kind == "tool.call"]
    assert event.by == "filter-agent" and event.data["ok"] is True


def test_a_failed_tool_call_is_in_the_trace_redacted(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    failed = _item("boom", {"x": 1}, error={"message": LEAKY})
    runner = Runner(_writes({"verdict": "yes"}, failed, _turn()))
    result = CodexRuntime(tracker, runner=runner).run(_task(), _tools(flow))
    assert result.trace[0].result.error is not None
    assert "abcd1234" not in result.trace[0].result.error
    assert result.trace[0].call.arguments == {"x": 1}


def test_other_servers_and_items_are_not_in_the_trace(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    other = json.dumps(
        {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "x", "tool": "t"}}
    )
    message = json.dumps({"type": "item.completed", "item": {"type": "agent_message"}})
    runner = Runner(_writes({"verdict": "yes"}, other, message, "{not json", _turn()))
    result = CodexRuntime(tracker, runner=runner).run(_task(), _tools(flow))
    assert result.ok and result.trace == []


class OtherExecutor:
    def call(self, call: ToolCall) -> ToolResult:
        return ToolResult(call_id=call.id, name=call.name, output=None)


def test_only_stage_tools_can_be_used(tracker: CostTracker) -> None:
    runner = Runner(_writes({"verdict": "yes"}))
    result = CodexRuntime(tracker, runner=runner).run(_task(), OtherExecutor())
    assert result.stop_reason == "error" and "StageTools" in (result.error or "")
    assert runner.argv == []


def test_no_budget_left_starts_no_process(flow: ProjectFlow, tracker: CostTracker) -> None:
    runner = Runner(_writes({"verdict": "yes"}))
    result = CodexRuntime(tracker, runner=runner).run(_task(budget_remaining_usd=0.0), _tools(flow))
    assert result.stop_reason == "budget" and runner.argv == []
    spent = CostTracker(flow.store, budget_usd=0.0)
    result = CodexRuntime(spent, runner=runner).run(_task(), _tools(flow))
    assert result.stop_reason == "budget" and runner.argv == []


@pytest.mark.parametrize(
    ("written", "reason"),
    [
        (None, "no submit_output call"),
        ("{broken", "unreadable"),
        ({"verdict": "maybe"}, "does not match the schema"),
    ],
)
def test_a_missing_or_invalid_output_is_invalid_output(
    flow: ProjectFlow, tracker: CostTracker, written: Any, reason: str
) -> None:
    act = (lambda argv: (0, _turn() + "\n", "")) if written is None else _writes(written, _turn())
    result = CodexRuntime(tracker, runner=Runner(act)).run(_task(), _tools(flow))
    assert result.stop_reason == "invalid_output"
    assert reason in (result.error or "")
    assert result.usage.tokens_in == 100  # the usage is still charged
    assert tracker.spent_usd > 0


def test_rejected_submissions_without_output_report_the_last_reason(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    def act(argv: list[str]) -> tuple[int, str, str]:
        target = Path(_option(_server_argv(argv), "--output"))
        rejected_path(target).write_text("output does not match the schema at verdict")
        return 0, _turn() + "\n", ""

    result = CodexRuntime(tracker, runner=Runner(act)).run(_task(), _tools(flow))
    assert result.stop_reason == "invalid_output"
    assert result.error == "output does not match the schema at verdict"
    assert tracker.spent_usd > 0


def test_output_rules_go_to_the_server_and_the_final_check(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    rules = {"properties": {"verdict": {"const": "no"}}}
    seen: dict[str, Any] = {}

    def act(argv: list[str]) -> tuple[int, str, str]:
        server = _server_argv(argv)
        seen["rules"] = json.loads(Path(_option(server, "--rules")).read_text())
        Path(_option(server, "--output")).write_text(json.dumps({"verdict": "yes"}))
        return 0, _turn() + "\n", ""

    result = CodexRuntime(tracker, runner=Runner(act)).run(_task(output_rules=rules), _tools(flow))
    assert seen["rules"] == rules
    assert result.stop_reason == "invalid_output" and "verdict" in (result.error or "")
    runner = Runner(_writes({"verdict": "yes"}, _turn()))
    CodexRuntime(tracker, runner=runner).run(_task(), _tools(flow))
    assert "--rules" not in _server_argv(runner.argv)


def test_a_non_zero_exit_is_an_error_redacted(flow: ProjectFlow, tracker: CostTracker) -> None:
    runner = Runner(lambda argv: (2, _turn() + "\n", f"fatal: {LEAKY}\n"))
    result = CodexRuntime(tracker, runner=runner).run(_task(), _tools(flow))
    assert result.stop_reason == "error"
    assert "exited with 2" in (result.error or "") and "abcd1234" not in (result.error or "")
    assert tracker.spent_usd > 0


def test_a_non_zero_exit_without_stderr_uses_the_error_event(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    failed = json.dumps({"type": "turn.failed", "error": {"message": "model not found"}})
    runner = Runner(lambda argv: (1, failed + "\n", ""))
    result = CodexRuntime(tracker, runner=runner).run(_task(), _tools(flow))
    assert result.stop_reason == "error" and "model not found" in (result.error or "")


@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (subprocess.TimeoutExpired(["codex"], 5), "did not finish within 5s"),
        (FileNotFoundError("codex"), "'codex' was not found"),
        (PermissionError(LEAKY), "PermissionError"),
    ],
)
def test_process_failures_are_errors(
    flow: ProjectFlow, tracker: CostTracker, raised: Exception, reason: str
) -> None:
    def act(argv: list[str]) -> tuple[int, str, str]:
        raise raised

    runner = Runner(act)
    result = CodexRuntime(tracker, runner=runner, timeout_s=5).run(_task(), _tools(flow))
    assert result.stop_reason == "error" and reason in (result.error or "")
    assert "abcd1234" not in (result.error or "")
    assert not any(f.exists() for f in runner.files)


def test_the_temporary_files_are_removed(flow: ProjectFlow, tracker: CostTracker) -> None:
    runner = Runner(_writes({"verdict": "yes"}, _turn()))
    assert CodexRuntime(tracker, runner=runner).run(_task(), _tools(flow)).ok
    assert runner.files and not any(f.exists() for f in runner.files)
    assert not runner.files[0].parent.exists()


def test_the_default_runner_runs_a_process() -> None:
    echo = "import sys; print(sys.stdin.read().upper())"
    code, out, err = run_process([sys.executable, "-c", echo], "hi", 30)
    assert (code, out.strip(), err) == (0, "HI", "")
    with pytest.raises(FileNotFoundError):
        run_process(["literate-no-such-binary"], "", 5)
    with pytest.raises(subprocess.TimeoutExpired):
        run_process([sys.executable, "-c", "import time; time.sleep(5)"], "", 0.2)


def test_make_runtime_builds_it(tracker: CostTracker) -> None:
    assert "codex" in RUNTIME_NAMES
    runtime = make_runtime("codex", tracker, model="gpt-5")
    assert isinstance(runtime, CodexRuntime) and runtime.model == "gpt-5"


def test_a_timeout_is_charged_from_the_partial_events(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    def act(argv: list[str]) -> tuple[int, str, str]:
        partial = _item("list_papers", {}) + "\n" + _turn(300, 40) + "\n"
        raise subprocess.TimeoutExpired(argv, 5, output=partial.encode())  # bytes, as it can be

    result = CodexRuntime(tracker, runner=Runner(act), timeout_s=5).run(_task(), _tools(flow))
    assert result.stop_reason == "error" and "charged for the 1 turn(s)" in (result.error or "")
    assert (result.usage.tokens_in, result.usage.tokens_out) == (300, 40)
    assert [e.call.name for e in result.trace] == ["list_papers"] and result.turns == 1
    (cost,) = flow.store.read("costs")
    assert cost.runtime == "codex" and cost.tokens_in == 300
    assert result.cost_usd == pytest.approx(cost.usd) and cost.usd > 0


def test_a_timeout_without_events_records_a_zero_entry(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    def act(argv: list[str]) -> tuple[int, str, str]:
        raise subprocess.TimeoutExpired(argv, 5)

    result = CodexRuntime(tracker, runner=Runner(act), timeout_s=5).run(_task(), _tools(flow))
    assert result.stop_reason == "error" and "0 turn(s)" in (result.error or "")
    (cost,) = flow.store.read("costs")
    assert cost.usd == 0.0


def test_turns_at_the_cap_without_output_are_max_turns(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    runner = Runner(lambda argv: (0, _turn() + "\n" + _turn() + "\n", ""))
    result = CodexRuntime(tracker, runner=runner).run(_task(max_turns=2), _tools(flow))
    assert result.stop_reason == "max_turns" and result.turns == 2
    result = CodexRuntime(tracker, runner=runner).run(_task(max_turns=3), _tools(flow))
    assert result.stop_reason == "invalid_output"


CHILD = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
    "print('started', flush=True)\n"
    "time.sleep(60)\n"
)


def test_a_timeout_kills_the_process_group(tmp_path: Path) -> None:
    import os
    import time

    pid_file = tmp_path / "child.pid"
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run_process([sys.executable, "-c", CHILD, str(pid_file)], "", 2.0)
    assert "started" in str(raised.value.output)
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(child, 9)
        pytest.fail("the grandchild outlived the timeout")


def test_tool_calls_count_as_turns(flow: ProjectFlow, tracker: CostTracker) -> None:
    shell = json.dumps({"type": "item.completed", "item": {"type": "command_execution"}})
    calls = [_item("list_papers", {}), _item("list_papers", {}), shell]
    runner = Runner(lambda argv: (0, "\n".join([*calls, _turn()]) + "\n", ""))
    result = CodexRuntime(tracker, runner=runner).run(_task(max_turns=3), _tools(flow))
    assert result.turns == 3 and result.stop_reason == "max_turns"
    assert len(result.trace) == 2  # only the literate server's calls are in the trace


ESCAPED = (
    "import os, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
    " start_new_session=True)\n"  # leaves the group, keeps the pipes
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
    "print('started', flush=True)\n"
    "time.sleep(60)\n"
)


def _gone(pid: int, wait_s: float = 5.0) -> bool:
    import os
    import time

    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_a_process_holding_the_pipes_cannot_block_the_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import time

    from literate.runtime import codex_adapter

    monkeypatch.setattr(codex_adapter, "DRAIN_S", 0.5)
    pid_file = tmp_path / "escaped.pid"
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            run_process([sys.executable, "-c", ESCAPED, str(pid_file)], "", 3.0)
        assert time.monotonic() - started < 15
        assert pid_file.exists()  # the escaped child held the pipes, so the drain bound mattered
        assert "started" in str(caught.value.output)  # the output gathered so far
    finally:
        if pid_file.exists():
            os.kill(int(pid_file.read_text()), 9)


LINGERING = (
    "import subprocess, sys\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
    " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
)


def test_a_normal_exit_leaves_no_process_of_the_group(tmp_path: Path) -> None:
    import os

    pid_file = tmp_path / "child.pid"
    code, _, _ = run_process([sys.executable, "-c", LINGERING, str(pid_file)], "", 30)
    assert code == 0
    child = int(pid_file.read_text())
    if not _gone(child):
        os.kill(child, 9)
        pytest.fail("a process of the group outlived a normal exit")


def test_eperm_from_the_group_kill_is_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS gives EPERM for a group of zombies, seen under load after a timeout's kill."""
    import os
    import time

    calls: list[int] = []

    def eperm(pid: int, sig: int) -> None:
        calls.append(pid)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", eperm)
    assert run_process([sys.executable, "-c", "print('ok')"], "", 30)[:2] == (0, "ok\n")
    assert calls  # the EPERM path ran
    calls.clear()
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):  # the leader would sleep for a minute
        run_process([sys.executable, "-c", "import time; time.sleep(60)"], "", 0.2)
    assert calls and time.monotonic() - started < 15  # killed directly, not waited out
