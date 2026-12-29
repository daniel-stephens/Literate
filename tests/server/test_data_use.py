"""``GET /api/data-use`` (H12-4b): where papers and questions are sent, from the running server's
own config, never a hard-coded list."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

from literate.connectors.base import FACTORIES
from literate.runtime import openai_adapter
from literate_server.routes import data_use
from tests.api.backends import ApiBackend

pytestmark = pytest.mark.postgres

KEY = "sk-test-not-a-real-key-4b"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server with only an OpenAI key, searching off, no policy and no bucket."""
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_BASE_URL",
        "LITERATE_LOCAL_BASE_URL",
        "LITERATE_OPENAI_MODEL",
        "LITERATE_FAKE_SCRIPT",
        "LITERATE_SEARCH",
        "IEEE_API_KEY",
        "SCOPUS_API_KEY",
        data_use.POLICY_ENV,
        data_use.BUCKET_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("LITERATE_RUNTIME", "openai")


def _facts(backend: ApiBackend) -> Any:
    answer = backend.client().get("data-use")
    assert answer.status_code == 200, answer.text
    assert KEY not in answer.text  # never a key
    return answer.json()


def test_it_needs_a_login(backend: ApiBackend) -> None:
    assert backend.client(login=False).get("data-use").status_code == 401


def test_it_names_the_configured_providers_hosts_and_models(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers = {p["runtime"]: p for p in _facts(backend)["providers"]}
    # the CLI runtimes (codex, the Claude Agent SDK) appear only where their tools are installed
    assert {"openai", "local"} <= set(providers) and not {"anthropic", "fake"} & set(providers)
    openai = providers["openai"]
    assert openai["host"] == "api.openai.com" and openai["default"] is True
    assert openai["models"][0] == openai_adapter.DEFAULT_MODEL
    assert openai["on_this_server"] is False and openai["note"] is None
    local = providers["local"]
    assert local["host"] == "localhost" and local["on_this_server"] is True and local["note"]

    monkeypatch.setenv("OPENAI_BASE_URL", "https://llm-gateway.example.org/v1")
    monkeypatch.setenv("LITERATE_OPENAI_MODEL", "gpt-house")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LITERATE_LOCAL_BASE_URL", "http://gpu.internal:8000/v1")
    providers = {p["runtime"]: p for p in _facts(backend)["providers"]}
    assert providers["openai"]["host"] == "llm-gateway.example.org"
    assert providers["openai"]["models"][0] == "gpt-house"
    assert providers["anthropic"]["host"] == "api.anthropic.com"
    assert providers["anthropic"]["default"] is False
    assert providers["local"]["host"] == "gpu.internal"
    assert providers["local"]["on_this_server"] is False


def test_every_agent_that_can_read_full_text_says_so() -> None:
    from literate.tools.allowlists import ALLOWLISTS, CONTEXT_ALLOWLISTS, PAGE_TOOLS

    covered = {name: sends for _, names, sends in data_use.STAGES for name in names}
    for name, tools in {**ALLOWLISTS, **CONTEXT_ALLOWLISTS}.items():
        if tools & PAGE_TOOLS:
            assert name in covered and "full text" in covered[name], name
    assert "full text" in covered["appraisal"]  # its first message carries the reports' pages
    # no agent runs at the search steps since #973 (review of #976, R1-6)
    assert "gather.search" not in covered and "gather.snowball" not in covered
    assert "attach" in covered["chat"]
    assert "abstract of every paper" in covered["gather.gaps"]  # the gap agent's message (H13-2)
    # query help sends the protocol and the person's own queries, no paper (review of #972, R1-5)
    assert "your own queries" in covered["gather.query_help"]
    assert "no paper" in covered["gather.query_help"]


def test_it_says_what_each_stage_sends(backend: ApiBackend) -> None:
    sends = " ".join(s["stage"] + ": " + s["sends"] for s in _facts(backend)["stages"])
    for words in ("questions and criteria", "title and abstract", "full text", "Chat"):
        assert words in sends, words


def test_it_names_the_databases_searches_go_to(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _facts(backend)["search"] == {"enabled": False, "databases": []}
    monkeypatch.setenv("LITERATE_SEARCH", "on")
    assert _facts(backend)["search"]["enabled"] is True  # Explore's pilots still search (#974)
    found = {d["name"]: d["host"] for d in _facts(backend)["search"]["databases"]}
    assert found["openalex"] == "api.openalex.org" and found["pubmed"] == "eutils.ncbi.nlm.nih.gov"
    assert "ieee" not in found and "scopus" not in found and "acm" not in found  # no key, no API


def test_every_connector_that_can_run_has_its_address() -> None:
    assert set(data_use.CONNECTOR_URLS) == set(FACTORIES) - {"acm"}


def test_it_says_where_files_are_kept(backend: ApiBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _facts(backend)["storage"]
    assert storage["files_dir"] and storage["backup_bucket"] is None
    assert storage["database_host"] == settings.DATABASES["default"]["HOST"]
    assert "@" not in storage["database_host"] and storage["database_host"]  # no credentials
    assert "@" not in str(storage)  # no credentials of the database's URL
    monkeypatch.setenv(data_use.BUCKET_ENV, "org-literate-backups")
    assert _facts(backend)["storage"]["backup_bucket"] == "org-literate-backups"


def test_the_policy_is_shown_as_is_or_said_to_be_unwritten(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    unset = _facts(backend)["policy"]
    assert unset == {"written": False, "text": data_use.NO_POLICY, "problem": None}
    assert "has not been written yet" in unset["text"]

    monkeypatch.setenv(data_use.POLICY_ENV, "Unpublished drafts may go to OpenAI under our DPA.")
    assert _facts(backend)["policy"] == {
        "written": True,
        "text": "Unpublished drafts may go to OpenAI under our DPA.",
        "problem": None,
    }

    policy = tmp_path / "policy.txt"
    policy.write_text("Line one.\n\nLine <two> & three.\n", encoding="utf-8")
    monkeypatch.setenv(data_use.POLICY_ENV, str(policy))
    assert _facts(backend)["policy"]["text"] == "Line one.\n\nLine <two> & three.\n"

    monkeypatch.setenv(data_use.POLICY_ENV, str(tmp_path / "missing.txt"))
    missing = _facts(backend)["policy"]
    assert missing["written"] is False and missing["text"] == data_use.NO_POLICY
    assert missing["problem"] == data_use.POLICY_UNREADABLE  # no server path or error text


def test_it_says_feedback_may_be_emailed_to_the_admin() -> None:
    """#989: the note is the person's own words, so the page says where else it goes."""
    from literate_server.routes.data_use import FEEDBACK

    assert "emailed to the server's admin" in FEEDBACK
