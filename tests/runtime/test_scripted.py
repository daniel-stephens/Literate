"""The fake runtime on a script file, and the explicit setting it needs (issue #462, H9-3)."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.api.config import check_llm
from literate.core.store import ProjectStore
from literate.runtime.base import AgentTask, Message, RuntimeConfigError, ToolCall, ToolResult
from literate.runtime.cost import CostTracker
from literate.runtime.scripted import SCRIPT_ENV, script_reason
from literate.runtime.select import RUNTIME_ENV, make_runtime

RULES: list[dict[str, Any]] = [
    {"stage": "filter", "contains": ["Gamma"], "output": {"verdict": "exclude"}},
    {"stage": "filter", "output": {"verdict": "include"}},
    {"contains": ["hello"], "output": {"reply": "hi"}},
]


class NoTools:
    def call(self, call: ToolCall) -> ToolResult:
        raise AssertionError("the script calls no tool")


@pytest.fixture
def tracker(tmp_path: Path) -> CostTracker:
    return CostTracker(ProjectStore.create(tmp_path, "demo", "Demo", "scoping"), budget_usd=1.0)


def _task(stage: str, text: str) -> AgentTask:
    message = Message(role="user", content=text)
    return AgentTask(system="s", messages=[message], budget_remaining_usd=1.0, stage=stage)


def test_fake_needs_the_explicit_setting(
    tracker: CostTracker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Naming the fake runtime is not enough: without LITERATE_FAKE_SCRIPT no run starts on it."""
    monkeypatch.setenv(RUNTIME_ENV, "fake")
    monkeypatch.delenv(SCRIPT_ENV, raising=False)
    with pytest.raises(RuntimeConfigError, match=f"{SCRIPT_ENV} is not set"):
        make_runtime("fake", tracker)
    assert check_llm("fake")["reason"] == f"{SCRIPT_ENV} is not set"
    client = TestClient(create_app(tmp_path / "served"))  # the server as `literate serve` builds it
    new = {"slug": "p", "name": "P", "review_type": "scoping"}
    assert client.post("/projects", json=new).status_code == 201
    assert client.post("/projects/p/checkpoints/project/approve", json={"by": "dana"}).is_success
    for body in ({}, {"runtime": "fake"}):  # the server's default, and a request that names it
        refused = client.post("/projects/p/checkpoints/scoping/run", json=body)
        assert refused.status_code == 422, body
        assert (
            f"cannot start the fake runtime: the fake runtime only plays a script: {SCRIPT_ENV}"
            in (refused.json()["detail"])
        )
    assert client.get("/projects/p").json()["status"] == "not_started"  # nothing ran


def test_script_file_answers_by_stage_and_text(
    tracker: CostTracker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "script.json"
    path.write_text(json.dumps(RULES))
    monkeypatch.setenv(SCRIPT_ENV, str(path))
    assert check_llm("fake")["active"] is True
    runtime = make_runtime("fake", tracker)
    assert runtime.name == "fake"
    assert runtime.run(_task("filter", "Gamma paper"), NoTools()).output == {"verdict": "exclude"}
    assert runtime.run(_task("filter", "Alpha paper"), NoTools()).output == {"verdict": "include"}
    assert runtime.run(_task("chat", "hello"), NoTools()).output == {"reply": "hi"}
    unmatched = runtime.run(_task("review", "Alpha paper"), NoTools())
    assert unmatched.stop_reason == "error"  # recorded as a failed run, never a made-up answer
    assert unmatched.error == "no rule in script.json matches this review run"


@pytest.mark.parametrize("content", [None, "not json", '{"output": 1}', '[{"contains": []}]'])
def test_unusable_script_file_is_refused(
    content: str | None, tracker: CostTracker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "script.json"
    if content is not None:
        path.write_text(content)
    monkeypatch.setenv(SCRIPT_ENV, str(path))
    with pytest.raises(RuntimeConfigError, match="cannot read the fake script"):
        make_runtime("fake", tracker)
    reason = script_reason()  # what GET /config and the LLM check report: not ready, and why
    assert reason is not None and "cannot read the fake script" in reason


def test_the_scripted_runtime_refuses_options_it_would_ignore(
    tracker: CostTracker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "script.json"
    path.write_text("[]")
    monkeypatch.setenv(SCRIPT_ENV, str(path))
    assert script_reason() is None
    with pytest.raises(RuntimeConfigError, match="takes no options"):
        make_runtime("fake", tracker, model="x")
