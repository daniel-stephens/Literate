"""The local runtime: the OpenAI loop on a local OpenAI-compatible server, at no cost (H5-7)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.store import ProjectStore
from literate.runtime import local_adapter
from literate.runtime.base import RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.local_adapter import (
    API_KEY_ENV,
    BASE_URL_ENV,
    DEFAULT_BASE_URL,
    MODEL_ENV,
    LocalRuntime,
    base_url_from_env,
)
from literate.runtime.select import make_runtime
from tests.runtime.test_openai import FakeClient, Tools, _task, fixture


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (BASE_URL_ENV, MODEL_ENV, API_KEY_ENV, "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo", "scoping")


@pytest.fixture
def tracker(store: ProjectStore) -> CostTracker:
    return CostTracker(store, budget_usd=0.01)


def test_runs_the_openai_loop_and_costs_nothing(tracker: CostTracker, store: ProjectStore) -> None:
    client = FakeClient([fixture("submit_output")])
    runtime = LocalRuntime(tracker, client=client, model="llama3.1")
    result = runtime.run(_task(), Tools())
    assert result.stop_reason == "completed" and result.output is not None
    assert client.requests[0]["model"] == "llama3.1"
    costs = store.read("costs")
    # the server names the model it ran (here the recorded response's name); still $0
    assert [(c.runtime, c.usd, c.price_source) for c in costs] == [("local", 0.0, "free")]
    assert costs[0].tokens_in > 0  # tokens are still counted


def test_a_model_is_required(tracker: CostTracker) -> None:
    with pytest.raises(RuntimeConfigError, match="no local model chosen"):
        LocalRuntime(tracker, client=FakeClient([]))


def test_the_client_points_at_the_address(
    tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: dict[str, object] = {}

    def fake_openai(**kwargs: object) -> FakeClient:
        built.update(kwargs)
        return FakeClient([])

    monkeypatch.setattr(local_adapter.openai, "OpenAI", fake_openai)
    runtime = make_runtime("local", tracker, base_url="http://box:8000/v1", model="qwen2.5")
    assert built == {"base_url": "http://box:8000/v1", "api_key": "local", "max_retries": 0}
    assert isinstance(runtime, LocalRuntime) and runtime.model == "qwen2.5"
    monkeypatch.setenv(MODEL_ENV, "mistral")
    monkeypatch.setenv(API_KEY_ENV, "secret-local")
    LocalRuntime(tracker)
    assert built["base_url"] == DEFAULT_BASE_URL and built["api_key"] == "secret-local"
    LocalRuntime(tracker, base_url="http://elsewhere:8000/v1")  # never the server's key elsewhere
    assert built["api_key"] == "local"


def test_base_url_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    assert base_url_from_env() == DEFAULT_BASE_URL
    monkeypatch.setenv(BASE_URL_ENV, " http://lm-studio:1234/v1 ")
    assert base_url_from_env() == "http://lm-studio:1234/v1"


def test_a_cloud_model_with_the_same_name_is_still_priced(tracker: CostTracker) -> None:
    tracker.charge_nothing_for("local")
    assert tracker.check("gpt-4o-mini", 1000, 1000, runtime="local") == 0.0
    assert tracker.check("gpt-4o-mini", 1000, 1000, runtime="openai") > 0.0
