"""``literate serve`` reads a git-ignored ``.env`` (H8-13, #430)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from literate.cli import EXIT_OK, EXIT_USER_ERROR, main
from literate.core.store import ProjectStore
from literate.runtime.cost import CostTracker
from literate.runtime.select import make_runtime, runtime_name_from_env

SECRET = "sk-test-not-a-real-key"


def _serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> dict[str, Any]:
    started: dict[str, Any] = {}

    def fake_run(app: Any, **kwargs: Any) -> None:
        started["app"], started["kwargs"] = app, kwargs

    monkeypatch.setattr(uvicorn, "run", fake_run)
    started["code"] = main(["--projects-dir", str(tmp_path / "projects"), "serve", *extra])
    return started


@pytest.fixture
def no_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # set, then delete: monkeypatch restores the original state, removing what the file adds
    for name in ("OPENAI_API_KEY", "LITERATE_RUNTIME"):
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.mark.usefixtures("no_key")
def test_serve_starts_the_openai_runtime_from_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={SECRET}\n")
    started = _serve(tmp_path, monkeypatch)
    assert started["code"] == EXIT_OK
    captured = capsys.readouterr()
    assert "OPENAI_API_KEY" in captured.err
    assert SECRET not in captured.out + captured.err  # the value is never printed
    config = TestClient(started["app"]).get("/config").json()
    openai = next(r for r in config["runtimes"] if r["name"] == "openai")
    assert (config["default_runtime"], openai["ready"]) == ("openai", True)
    store = ProjectStore.create(tmp_path / "projects", "demo", "Demo", "systematic")
    runtime = make_runtime(runtime_name_from_env(), CostTracker(store, budget_usd=1.0))
    assert runtime.name == "openai"  # built with the key from the file, no call made


@pytest.mark.usefixtures("no_key")
def test_serve_without_env_file_says_the_key_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _serve(tmp_path, monkeypatch)
    config = TestClient(started["app"]).get("/config").json()
    openai = next(r for r in config["runtimes"] if r["name"] == "openai")
    assert openai["reason"] == "OPENAI_API_KEY is not set"


@pytest.mark.usefixtures("no_key")
def test_serve_env_file_option_and_shell_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "keys.env"
    other.write_text(f"OPENAI_API_KEY={SECRET}\n")
    monkeypatch.setenv("OPENAI_API_KEY", "from-shell")
    started = _serve(tmp_path, monkeypatch, "--env-file", str(other))
    assert started["code"] == EXIT_OK
    assert os.environ["OPENAI_API_KEY"] == "from-shell"
    assert "OPENAI_API_KEY" not in capsys.readouterr().err


@pytest.mark.usefixtures("no_key")
def test_serve_unreadable_env_file_is_a_user_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".env").write_bytes(b"\xff\xfe\x00bad")
    started = _serve(tmp_path, monkeypatch)
    assert started["code"] == EXIT_USER_ERROR
    assert "app" not in started


@pytest.mark.usefixtures("no_key")
def test_serve_a_named_env_file_that_is_missing_is_a_user_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = _serve(tmp_path, monkeypatch, "--env-file", str(tmp_path / "typo.env"))
    assert started["code"] == EXIT_USER_ERROR and "app" not in started
    assert "no env file at" in capsys.readouterr().err
