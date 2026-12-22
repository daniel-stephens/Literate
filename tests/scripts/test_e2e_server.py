"""The browser tests' server launcher (scripts/e2e_server.py, H10-6a): its environment."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("e2e_server", ROOT / "scripts" / "e2e_server.py")
assert spec and spec.loader
e2e_server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e2e_server)


def test_a_url_gets_a_new_database_name() -> None:
    url = "postgres://u:p@127.0.0.1:5432/literate?sslmode=disable"
    assert e2e_server.with_path(url, "e2e") == "postgres://u:p@127.0.0.1:5432/e2e?sslmode=disable"
    assert e2e_server.with_path("redis://127.0.0.1:6379/0", "1") == "redis://127.0.0.1:6379/1"


def test_the_servers_get_no_key_and_play_the_script(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("OPENAI_API_KEY", "IEEE_API_KEY", "OPENALEX_EMAIL"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("LITERATE_ENV", "production")
    env = e2e_server.server_env("postgres://db/x", "redis://r/1", tmp_path, "literate_e2e_x")
    assert not {"OPENAI_API_KEY", "IEEE_API_KEY", "OPENALEX_EMAIL"} & env.keys()
    assert env["LITERATE_ENV"] == "dev"
    assert env["LITERATE_RUNTIME"] == "fake" and env["LITERATE_SEARCH"] == "off"
    assert Path(env["LITERATE_FAKE_SCRIPT"]) == ROOT / "web" / "e2e" / "script.json"
    assert env["DATABASE_URL"] == "postgres://db/x" and env["LITERATE_FILES_DIR"] == str(tmp_path)
    assert env["LITERATE_CELERY_QUEUE"] == "literate_e2e_x"  # never another server's queue
    assert '"purge"' not in (ROOT / "scripts" / "e2e_server.py").read_text()
