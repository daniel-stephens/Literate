"""The LLM connection check and runs on a local LLM through the API (H5-7)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.api.config import check_llm, server_config
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn

HUMAN = "dana"
KEYS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "LITERATE_RUNTIME",
    "LITERATE_LOCAL_BASE_URL",
    "LITERATE_LOCAL_MODEL",
    "LITERATE_LOCAL_API_KEY",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)


def _transport(
    status: int = 200, body: Any = None, seen: list[httpx2.Request] | None = None
) -> Any:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        if body is None:
            return httpx2.Response(
                status, json={"object": "list", "data": [{"id": "llama3.1"}, {"id": "qwen2.5"}]}
            )
        return httpx2.Response(
            status, content=body if isinstance(body, bytes) else json.dumps(body).encode()
        )

    return httpx2.MockTransport(handle)


def test_a_local_server_that_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx2.Request] = []
    result = check_llm("local", "llama3.1", "http://box:11434/v1/", _transport(seen=seen))
    assert result["active"] is True and result["reason"] is None
    assert result["models"] == ["llama3.1", "qwen2.5"] and result["model_listed"] is True
    assert result["base_url"] == "http://box:11434/v1"
    assert str(seen[0].url) == "http://box:11434/v1/models"
    assert "authorization" not in seen[0].headers  # no key set: none sent


@pytest.mark.parametrize(
    ("capabilities", "tools"),
    [(["completion", "tools"], True), (["completion", "vision"], False), (None, None)],
)
def test_whether_an_ollama_model_can_call_tools(capabilities: Any, tools: bool | None) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/show":
            assert json.loads(request.content) == {"model": "gemma3:4b"}
            if capabilities is None:
                return httpx2.Response(404, json={"error": "not found"})
            return httpx2.Response(200, json={"capabilities": capabilities})
        return httpx2.Response(200, json={"data": [{"id": "gemma3:4b"}]})

    result = check_llm("local", "gemma3:4b", "http://box:11434/v1", httpx2.MockTransport(handle))
    assert result["active"] is True and result["tools"] is tools


def test_not_ollama_is_unknown_tools() -> None:
    result = check_llm("local", "llama3.1", "http://box:8000/openai", _transport())
    assert result["tools"] is None


def test_the_default_model_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    body = {"data": [{"id": "gpt-4o-mini"}]}
    result = check_llm("openai", None, None, _transport(body=body))
    assert result["model"] == "gpt-4o-mini" and result["model_listed"] is True


def test_an_untagged_ollama_name_matches_latest() -> None:
    body = {"data": [{"id": "llama3.1:latest"}, {"id": "qwen2.5:7b"}]}
    assert check_llm("local", "llama3.1", "http://box:8000/x", _transport(body=body))[
        "model_listed"
    ]
    assert (
        check_llm("local", "qwen2.5", "http://box:8000/x", _transport(body=body))["model_listed"]
        is False
    )  # only :latest is implied


def test_a_model_the_server_does_not_have() -> None:
    result = check_llm("local", "gpt-oss", "http://box:11434/v1", _transport())
    assert result["active"] is True and result["model_listed"] is False


def test_the_local_defaults_and_key_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LITERATE_LOCAL_BASE_URL", "http://lm:1234/v1")
    monkeypatch.setenv("LITERATE_LOCAL_API_KEY", "local-secret")
    seen: list[httpx2.Request] = []
    result = check_llm("local", None, None, _transport(seen=seen))
    assert str(seen[0].url) == "http://lm:1234/v1/models"
    assert seen[0].headers["authorization"] == "Bearer local-secret"
    assert "local-secret" not in json.dumps(result)
    seen.clear()
    check_llm("local", None, "http://elsewhere:9/v1", _transport(seen=seen))
    assert "authorization" not in seen[0].headers  # the key never goes to another address


@pytest.mark.parametrize(
    ("transport", "reason"),
    [
        (_transport(401, {"error": "bad key"}), "refused the key (HTTP 401)"),
        (_transport(500, {"error": "down"}), "answered HTTP 500"),
        (_transport(200, b"<html>not json</html>"), "did not answer with a model list"),
    ],
)
def test_a_server_that_does_not_answer_properly(transport: Any, reason: str) -> None:
    result = check_llm("local", "llama3.1", "http://box:11434/v1", transport)
    assert result["active"] is False and reason in result["reason"]


def test_a_server_that_cannot_be_reached() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    result = check_llm("local", "llama3.1", "http://box:11434/v1", httpx2.MockTransport(refuse))
    assert result["active"] is False
    assert result["reason"] == "cannot reach http://box:11434/v1/models: ConnectError"


def test_openai_needs_its_key_and_sends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    assert check_llm("openai", "gpt-4o-mini")["reason"] == "OPENAI_API_KEY is not set"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    seen: list[httpx2.Request] = []
    result = check_llm("openai", "llama3.1", None, _transport(seen=seen))
    assert str(seen[0].url) == "https://api.openai.com/v1/models"
    assert seen[0].headers["authorization"] == "Bearer sk-secret"
    assert result["active"] is True and "sk-secret" not in json.dumps(result)


def test_anthropic(monkeypatch: pytest.MonkeyPatch) -> None:
    assert check_llm("anthropic")["reason"] == "ANTHROPIC_API_KEY is not set"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-secret")
    seen: list[httpx2.Request] = []
    body = {"data": [{"id": "claude-opus-5-5"}]}
    result = check_llm("anthropic", "claude-opus-5-5", None, _transport(body=body, seen=seen))
    assert seen[0].headers["x-api-key"] == "ant-secret" and result["model_listed"] is True


def test_runtimes_without_an_endpoint_and_bad_names(monkeypatch: pytest.MonkeyPatch) -> None:
    assert check_llm("fake")["active"] is False  # only with a script file (test_scripted.py)
    assert check_llm("nope")["reason"] == "unknown runtime 'nope'"
    monkeypatch.setenv("LITERATE_RUNTIME", "bad")
    assert check_llm(None)["active"] is False


def test_server_config_lists_the_local_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_LOCAL_MODEL", "llama3.1")
    local = next(r for r in server_config()["runtimes"] if r["name"] == "local")
    assert local["default_model"] == "llama3.1" and local["base_url"] == "http://localhost:11434/v1"
    assert local["ready"] is True and local["model_env"] == "LITERATE_LOCAL_MODEL"


# ---- through the API ---------------------------------------------------------------------------


class Factory:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, name: str, tracker: CostTracker, **options: Any) -> Any:
        self.calls.append((name, options))
        return FakeRuntime(lambda messages: FakeTurn.final({"reply": "ok"}), tracker)


def test_a_review_on_a_local_llm(tmp_path: Path) -> None:
    factory = Factory()
    client = TestClient(create_app(tmp_path, runtime_factory=factory))
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    saved = client.put(
        "/projects/demo/config",
        json={
            "by": HUMAN,
            "runtime": "local",
            "model": "llama3.1",
            "base_url": "http://box:11434/v1",
        },
    )
    assert saved.json()["base_url"] == "http://box:11434/v1"
    assert client.post("/projects/demo/chat", json={"text": "hi"}).status_code == 200
    assert factory.calls == [("local", {"model": "llama3.1", "base_url": "http://box:11434/v1"})]
    bad = client.put("/projects/demo/config", json={"by": HUMAN, "base_url": "ftp://x"})
    assert bad.status_code == 422 and "not an http(s) URL" in bad.json()["detail"]


def test_check_route_refuses_a_non_http_address(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    bad = client.post("/config/llm/check", json={"runtime": "local", "base_url": "file:///etc"})
    assert bad.status_code == 422


def test_check_route(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[Any, ...]] = []

    def fake_check(*args: Any) -> dict[str, Any]:
        calls.append(args)
        return {"runtime": "local", "active": True}

    monkeypatch.setattr("literate.api.app.check_llm", fake_check)
    client = TestClient(create_app(tmp_path))
    body = {"runtime": "local", "model": "llama3.1", "base_url": "http://box/v1"}
    assert client.post("/config/llm/check", json=body).json()["active"] is True
    assert calls == [("local", "llama3.1", "http://box/v1")]
