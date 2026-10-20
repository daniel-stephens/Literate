"""API keys never leave the runtime in an error message (PR #107 R1-1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from literate.core.store import ProjectStore
from literate.runtime import anthropic_adapter, openai_adapter
from literate.runtime.base import ToolCall
from literate.runtime.cost import CostTracker
from literate.stages.base import run_agent
from tests.runtime.test_anthropic import _task as anthropic_task
from tests.runtime.test_anthropic import runtime as anthropic_runtime

LEAKY = "Incorrect API key provided: ssk-proj-abcd1234********************WXYZ."


def _clean(text: str | None) -> None:
    assert text is not None and "sk-***" in text
    assert "abcd1234" not in text and "WXYZ" not in text


@pytest.fixture
def tracker(tmp_path: Path) -> CostTracker:
    return CostTracker(ProjectStore.create(tmp_path, "keys", "Keys", "scoping"), budget_usd=5.0)


def test_the_anthropic_adapter_redacts_api_errors(tracker: CostTracker) -> None:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.AuthenticationError(
        LEAKY, response=httpx2.Response(401, request=request), body=None
    )
    rt, _ = anthropic_runtime(tracker, [error])
    result = rt.run(anthropic_task(), _NoTools())
    assert result.stop_reason == "error"
    _clean(result.error)


class _NoTools:
    def call(self, call: ToolCall) -> Any:
        raise AssertionError("no tool calls expected")


class _LeakyTools:
    def call(self, call: ToolCall) -> Any:
        raise RuntimeError(LEAKY)


@pytest.mark.parametrize("module", [openai_adapter, anthropic_adapter])
def test_tool_errors_are_redacted(module: Any) -> None:
    result = module._safe_call(_LeakyTools(), ToolCall(id="c1", name="read_brief"))
    _clean(result.error)


def test_run_agent_redacts_a_raising_runtime(tracker: CostTracker) -> None:
    from tests.runtime.test_openai import _task

    class Raising:
        name = "raising"

        def run(self, task: Any, tools: Any) -> Any:
            raise RuntimeError(LEAKY)

    result, usage_known = run_agent(Raising(), _task(), _NoTools(), tracker)  # type: ignore[arg-type]
    assert result.stop_reason == "error" and not usage_known
    _clean(result.error)
