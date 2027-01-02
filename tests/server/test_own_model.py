"""Bring your own model (#990): with ``LITERATE_SERVER_MODELS=off`` every run uses the review's
model connection, on its owner's key, or is refused with 409; no run falls back to a server key
or the server's default local address, whatever the mode."""

from __future__ import annotations

from typing import Any

import pytest

import literate.api.jobs  # registers the agent job kinds
import literate.ingest.upload  # noqa: F401  (registers ingest)
from literate.api.context import OWN_MODEL, OwnModelNeededError
from literate.core.jobs import JobEnv, job_kinds, run_job
from literate.runtime.connection import ModelConnection
from literate.runtime.local_adapter import LocalRuntime
from literate.runtime.select import SERVER_MODELS_ENV
from tests.api.backends import TEST_USER, ApiBackend, ApiClient
from tests.server.test_connections import (  # noqa: F401  (fixtures)
    KEY,
    OLLAMA,
    OPENAI,
    _create,
    _env,
    _name_in_config,
    client,
)

pytestmark = pytest.mark.postgres

SERVER_LOCAL_KEY = "server-local-key-never-for-a-connection"
NO_MODEL = {"ingest"}
"""Job kinds that call no model: ingest reads PDFs and runs Tesseract on the server."""


def product_kinds() -> set[str]:
    """The registered job kinds, less those the test suite registers for itself (``test.*``)."""
    return {k for k in job_kinds() if not k.startswith("test.")}


ARGS = {"runtime": None, "model": None, "checkpoint": "filter", "request": "", "connection": None}


class BuiltError(Exception):
    """Stops a job kind right after its runtime was built: the walk needs no model's answer."""


@pytest.fixture
def own_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The AWS server: the mode off, no server key, and a local model server of its own whose key
    must never reach a person's connection (its address is the connection's, on purpose)."""
    monkeypatch.setenv(SERVER_MODELS_ENV, "off")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "LITERATE_RUNTIME", "LITERATE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LITERATE_LOCAL_BASE_URL", OLLAMA["base_url"])
    monkeypatch.setenv("LITERATE_LOCAL_API_KEY", SERVER_LOCAL_KEY)


def _walk(api: ApiClient, store: Any) -> dict[str, Any]:
    """Each job kind's runtime, as it builds it through the server's ``runtime_for``."""
    built: dict[str, Any] = {}
    for kind in sorted(product_kinds()):
        if kind in NO_MODEL:
            continue

        def runtime_for(*args: Any, kind: str = kind, **task: Any) -> Any:
            built[kind] = api.context.runtime_for(*args, **task)
            raise BuiltError

        with pytest.raises(BuiltError):
            run_job(kind, JobEnv(store, runtime_for=runtime_for), dict(ARGS))
    return built


def test_every_run_kind_runs_on_the_reviews_connection_and_never_a_server_key(
    backend: ApiBackend,
    client: ApiClient,  # noqa: F811
    own_only: None,
) -> None:
    store = backend.open("demo")
    local = _create(client, OLLAMA)  # a keyless local connection at the server's own address
    assert _name_in_config(client, local["id"]).status_code == 200
    built = _walk(client, store)
    assert set(built) == product_kinds() - NO_MODEL and len(built) >= 14
    for kind, (_, runtime, model) in built.items():
        assert (runtime.name, model) == ("local", OLLAMA["model"]), kind
        assert runtime._client.api_key == "local", kind  # the placeholder, not the server's key

    mine = _create(client, OPENAI)
    _name_in_config(client, mine["id"])
    for kind, (_, runtime, model) in _walk(client, store).items():
        assert (runtime.name, model, runtime._client.api_key) == ("openai", "gpt-4.1", KEY), kind


def test_without_a_connection_every_run_kind_is_refused(
    backend: ApiBackend,
    client: ApiClient,  # noqa: F811
    own_only: None,
) -> None:
    store = backend.open("demo")
    for kind in sorted(product_kinds() - NO_MODEL):
        env = JobEnv(store, runtime_for=client.context.runtime_for)
        with pytest.raises(OwnModelNeededError, match="add your own model under Model connections"):
            run_job(kind, env, dict(ARGS))


def test_a_request_naming_a_server_runtime_is_refused_even_with_a_connection(
    backend: ApiBackend,
    client: ApiClient,  # noqa: F811
    own_only: None,
) -> None:
    _name_in_config(client, _create(client, OPENAI)["id"])
    store = backend.open("demo")
    for name, model in (("openai", None), (None, "gpt-4.1"), ("local", "llama3.1")):
        with pytest.raises(OwnModelNeededError):
            client.context.runtime_for(store, name, model)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("projects/demo/checkpoints/scoping/run", {}),
        ("projects/demo/checkpoints/scoping/explore", {"request": "not sure"}),
    ],
)
def test_a_run_start_answers_409_and_queues_nothing(
    backend: ApiBackend,
    client: ApiClient,  # noqa: F811
    own_only: None,
    path: str,
    body: dict[str, Any],
) -> None:
    from literate.core.flow import ProjectFlow
    from literate.core.models import PaperRecord

    flow = ProjectFlow.open(backend.root, "demo")
    flow.approve("project", by=TEST_USER)  # at scoping, so only the model can stop the run
    flow.store.write_paper(PaperRecord(id="p1", title="A paper", source="upload"))
    before = [e.kind for e in backend.open("demo").read("events")]
    answer = client.post(path, json=body)
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == OWN_MODEL
    after = [e.kind for e in backend.open("demo").read("events")]
    assert after == before  # no job.queued, nothing written


def test_the_config_offers_no_server_runtime_and_the_llm_check_is_refused(
    client: ApiClient,  # noqa: F811
    own_only: None,
) -> None:
    config = client.get("config").json()
    assert (config["server_models"], config["runtimes"], config["default_runtime"]) == (
        False,
        [],
        None,
    )
    check = client.post("config/llm/check", json={"runtime": "local"})
    assert check.status_code == 409 and check.json()["detail"] == OWN_MODEL


def test_with_the_mode_on_the_server_still_offers_its_runtimes(
    client: ApiClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(SERVER_MODELS_ENV, raising=False)
    config = client.get("config").json()
    assert config["server_models"] is True and config["runtimes"]


def test_the_data_use_page_says_who_pays(
    client: ApiClient,  # noqa: F811
    own_only: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    billing = client.get("data-use").json()["billing"]
    assert "model connection its owner chose" in billing and "server's own" not in billing
    monkeypatch.setenv(SERVER_MODELS_ENV, "on")
    assert "server's own models" in client.get("data-use").json()["billing"]


def test_a_local_connection_never_gets_the_servers_local_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the mode: even at the server's own default address."""
    monkeypatch.setenv("LITERATE_LOCAL_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LITERATE_LOCAL_API_KEY", SERVER_LOCAL_KEY)
    connection = ModelConnection(
        name="Mine",
        kind="openai-compatible",
        model="llama3.1",
        host="localhost",
        base_url="http://localhost:11434/v1",
    )
    runtime = LocalRuntime(None, **connection.options())  # type: ignore[arg-type]
    assert runtime._client.api_key == "local"
    server = LocalRuntime(None, model="llama3.1")  # type: ignore[arg-type]
    assert server._client.api_key == SERVER_LOCAL_KEY  # the server's own runtime keeps it


@pytest.mark.parametrize(
    ("kind", "fields", "says"),
    [
        ("openai", {"api_key": None}, "has no key"),
        ("anthropic", {"api_key": ""}, "has no key"),
        ("openai-compatible", {"base_url": None}, "has no address"),
    ],
)
def test_a_connection_missing_its_key_or_address_is_refused_at_run_time(
    kind: str, fields: dict[str, Any], says: str
) -> None:
    connection = ModelConnection(
        name="Mine", kind=kind, model="m", host="h", **{"api_key": "k", "base_url": "u", **fields}
    )
    with pytest.raises(ValueError, match=says):
        connection.options()


def test_a_bad_switch_stops_the_start() -> None:
    from literate_server.config import ConfigError, load

    with pytest.raises(ConfigError, match="LITERATE_SERVER_MODELS must be on or off"):
        load({"DATABASE_URL": "postgres://u:p@db:5432/x", SERVER_MODELS_ENV: "sometimes"})
    assert load({"DATABASE_URL": "postgres://u:p@db:5432/x", SERVER_MODELS_ENV: "off"})
    assert TEST_USER  # the client fixture's owner names the connections


def test_a_later_stage_run_answers_409_too(
    backend: ApiBackend,
    client: ApiClient,  # noqa: F811
    own_only: None,
    tmp_path: Any,
) -> None:
    from tests.stages import test_appraisal

    test_appraisal.at_appraisal(tmp_path)  # project "sys", at appraisal, owned by the test user
    before = len(backend.open("sys").read("events"))
    answer = client.post("projects/sys/appraisal/run", json={})
    assert (answer.status_code, answer.json()["detail"]) == (409, OWN_MODEL)
    assert len(backend.open("sys").read("events")) == before


def test_a_chat_message_answers_409_and_writes_nothing(
    backend: ApiBackend,
    client: ApiClient,  # noqa: F811
    own_only: None,
) -> None:
    """A chat turn calls the model in the request itself: refused before the chat is written."""
    answer = client.post("projects/demo/chat", json={"text": "What should I review?"})
    assert (answer.status_code, answer.json()["detail"]) == (409, OWN_MODEL)
    assert backend.open("demo").read("chat") == []


def test_no_cost_estimate_on_a_server_model_that_would_refuse_the_run(
    client: ApiClient,  # noqa: F811
    own_only: None,
) -> None:
    """Review of #993, R1-1."""
    answer = client.get("projects/demo/cost-estimate", params={"run": "scoping"})
    assert (answer.status_code, answer.json()["detail"]) == (409, OWN_MODEL)


def test_a_server_anthropic_token_never_goes_out_with_a_connections_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of #993, R1-3: the SDK reads ANTHROPIC_AUTH_TOKEN only when no key is passed."""
    from literate.runtime.anthropic_adapter import AnthropicRuntime

    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "server-token")
    runtime = AnthropicRuntime(None, api_key="person-key")  # type: ignore[arg-type]
    assert runtime._client.auth_token is None
    assert runtime._client.auth_headers == {"X-Api-Key": "person-key"}
