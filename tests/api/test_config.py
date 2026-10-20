"""GET /config: what the server can run with, and never a secret."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.api.config import server_config

KEYS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "LITERATE_RUNTIME",
    "LITERATE_BUDGET_USD",
    "LITERATE_OPENAI_MODEL",
    "LITERATE_ANTHROPIC_MODEL",
    "LITERATE_AUTO_APPROVE",
    "IEEE_API_KEY",
    "ACM_API_KEY",
    "SCOPUS_API_KEY",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)


def _by_name(items: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    return {str(item["name"]): item for item in items}


def test_reports_readiness_without_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-very-secret-value")
    monkeypatch.setenv("SCOPUS_API_KEY", "scopus-secret")
    monkeypatch.setenv("LITERATE_OPENAI_MODEL", "gpt-test")
    config = server_config(which=lambda _: None, has_module=lambda _: False)
    text = json.dumps(config)
    assert "sk-very-secret-value" not in text and "scopus-secret" not in text
    runtimes = _by_name(config["runtimes"])
    assert runtimes["openai"]["ready"] is True
    assert runtimes["openai"]["default_model"] == "gpt-test"
    assert runtimes["anthropic"] == {
        "name": "anthropic",
        "default_model": "claude-haiku-4-5",
        "model_env": "LITERATE_ANTHROPIC_MODEL",
        "ready": False,
        "reason": "ANTHROPIC_API_KEY is not set",
        "models": runtimes["anthropic"]["models"],
    }
    priced = {m["id"] for m in runtimes["anthropic"]["models"]}  # type: ignore[attr-defined]
    assert "claude-opus-5-5" in priced and "gpt-4o-mini" not in priced
    openai_models = runtimes["openai"]["models"]
    assert "gpt-4o-mini" in {m["id"] for m in openai_models}  # type: ignore[attr-defined]
    assert runtimes["codex"]["reason"] == "the codex CLI is not on PATH"
    assert runtimes["claude_agent_sdk"]["ready"] is False
    connectors = _by_name(config["connectors"])
    assert connectors["scopus"]["ready"] is True
    assert connectors["ieee"] == {
        "name": "ieee",
        "ready": False,
        "reason": "IEEE_API_KEY is not set",
    }
    assert connectors["arxiv"]["ready"] is True
    assert config["default_runtime"] == "openai"
    assert config["budget_usd"] == 25.0
    assert config["auto_approve"] is False
    assert config["problems"] == []


def test_finds_the_cli_runtimes_when_installed() -> None:
    config = server_config(which=lambda name: f"/usr/bin/{name}", has_module=lambda _: True)
    runtimes = _by_name(config["runtimes"])
    assert runtimes["codex"]["ready"] is True
    assert runtimes["claude_agent_sdk"]["ready"] is True


def test_reports_a_bad_environment_instead_of_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "nope")
    monkeypatch.setenv("LITERATE_BUDGET_USD", "lots")
    monkeypatch.setenv("LITERATE_AUTO_APPROVE", "1")
    config = server_config(which=lambda _: None, has_module=lambda _: False)
    assert config["default_runtime"] is None
    assert config["budget_usd"] is None
    assert config["auto_approve"] is True
    assert len(config["problems"]) == 2
    assert "LITERATE_RUNTIME='nope'" in config["problems"][0]


def test_route(tmp_path: Path) -> None:
    response = TestClient(create_app(tmp_path)).get("/config")
    assert response.status_code == 200
    body = response.json()
    assert {r["name"] for r in body["runtimes"]} >= {"openai", "anthropic", "codex"}
    assert body["budget_env"] == "LITERATE_BUDGET_USD"
    assert body["fallback_price"] == {"input_usd": 20.0, "output_usd": 120.0}


def test_a_broken_connector_factory_is_a_problem_not_a_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> object:
        raise RuntimeError("factory bug")

    monkeypatch.setattr("literate.api.config.available_connectors", broken)
    config = server_config(which=lambda _: None, has_module=lambda _: False)
    assert all(not c["ready"] for c in config["connectors"])
    assert any("factory bug" in p for p in config["problems"])
