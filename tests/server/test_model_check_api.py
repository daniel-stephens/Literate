"""The model check over the server (H13-6b, #616): who may run it, on which model, and its
results and estimate."""

from __future__ import annotations

import time
from typing import Any

import pytest
from cryptography.fernet import Fernet

from literate.core.model_check import MODEL_CHECKED
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate_server import members
from literate_server.connections import address, secret
from literate_server.routes.config import NOT_YOURS
from literate_server.routes.data_use import CHECKED_NOTE
from tests.api.backends import TEST_USER, ApiBackend, ApiClient
from tests.stages.test_filter import _output, _to_filter
from tests.stages.test_model_check import EXCLUDED, INCLUDED, PAPERS, WRONG

pytestmark = pytest.mark.postgres

OPENAI = {"name": "Lab OpenAI", "kind": "openai", "model": "gpt-4.1", "api_key": "sk-not-real-1"}
CHECK = "projects/demo/screening/model-check"


class _Factory:
    """Builds a fake runtime for any runtime name, recording the name and options it was asked
    for (a connection's ``openai`` with its model and key, too)."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        self.asked.append((name, options))

        def script(messages: list[Any]) -> FakeTurn:
            paper = messages[0].content.split("Paper id: ", 1)[1].split("\n", 1)[0]
            include = paper in INCLUDED or paper in WRONG
            return FakeTurn.final(_output() if include else _output(e1="met"))

        return FakeRuntime(script, tracker, model=options.get("model") or "fake-1")


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    monkeypatch.setenv(secret.SECRET_ENV, Fernet.generate_key().decode())


@pytest.fixture
def factory() -> _Factory:
    return _Factory()


@pytest.fixture
def client(backend: ApiBackend, factory: _Factory) -> ApiClient:
    """``dana`` owns ``demo``, at ``filter`` with 12 papers she decided (6 in, 6 out)."""
    flow = backend.create("demo")
    _to_filter(flow, start=False, papers=PAPERS)
    rows = [(p, "include", "I1", "in") for p in INCLUDED]
    rows += [(p, "exclude", "E1", "out") for p in EXCLUDED]
    flow.decide(rows, by=TEST_USER)
    return backend.client(factory)


def _done(client: ApiClient, started: Any) -> dict[str, Any]:
    assert started.status_code == 202, started.text
    job = started.json()["job_id"]
    for _ in range(500):
        state = client.get(f"projects/demo/jobs/{job}").json()
        if state["state"] != "running":
            assert state["state"] == "done", state
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_a_reviewer_checks_the_servers_model_and_reads_the_result(
    backend: ApiBackend, client: ApiClient
) -> None:
    assert client.get(CHECK).json() == {"checks": []}
    decisions = len(backend.open("demo").read("decisions"))
    ben = client.as_user("ben", "demo")  # a reviewer
    _done(ben, ben.post(CHECK, json={"by": "ben", "model": "fake-2", "size": 12}))
    (check,) = client.get(CHECK).json()["checks"]
    assert (check["model"], check["runtime"], check["by"]) == ("fake-2", "fake", "ben")
    assert (check["n"], check["connection"], check["connection_name"]) == (12, None, None)
    assert check["agreement"] == pytest.approx(10 / 12) and check["kappa"] == pytest.approx(2 / 3)
    assert {d["paper_id"] for d in check["disagreements"]} == WRONG
    assert set(check["disagreements"][0]) == {"paper_id", "title", "person", "model", "reason"}
    store = backend.open("demo")
    assert len(store.read("decisions")) == decisions
    assert [e.kind for e in store.read("events")].count(MODEL_CHECKED) == 1
    rita = client.as_user("rita", "demo", role=members.READ_ONLY)
    assert rita.post(CHECK, json={"by": "rita"}).status_code == 403
    assert rita.get(CHECK).status_code == 200


def test_a_connection_is_checked_only_by_its_owner_as_an_owner(
    client: ApiClient, factory: _Factory
) -> None:
    made = client.post("connections", json=OPENAI).json()
    ben = client.as_user("ben", "demo")
    bens = ben.post("connections", json={**OPENAI, "name": "Ben's"}).json()
    assert ben.post(CHECK, json={"by": "ben", "connection": bens["id"]}).status_code == 403
    taken = client.post(CHECK, json={"by": TEST_USER, "connection": bens["id"]})
    assert taken.status_code == 422 and taken.json()["detail"] == NOT_YOURS.format(id=bens["id"])
    both = client.post(CHECK, json={"by": TEST_USER, "connection": made["id"], "model": "x"})
    assert both.status_code == 422
    _done(client, client.post(CHECK, json={"by": TEST_USER, "connection": made["id"]}))
    name, options = factory.asked[-1]
    assert name == "openai" and options["api_key"] == OPENAI["api_key"]
    (check,) = client.get(CHECK).json()["checks"]
    assert (check["model"], check["connection"], check["connection_name"]) == (
        "gpt-4.1",
        made["id"],
        "Lab OpenAI",
    )
    assert check["connection_host"] == "api.openai.com"


def test_data_use_lists_the_host_of_a_connection_a_check_used(client: ApiClient) -> None:
    """A member sees where a check sent the papers (#621 R1-2): an owner's other connection,
    with a note, and still once it is deleted (the event recorded its host)."""
    made = client.post("connections", json=OPENAI).json()
    ben = client.as_user("ben", "demo")  # a reviewer

    def checked(who: ApiClient) -> list[dict[str, Any]]:
        found = who.get("data-use", params={"project": "demo"}).json()["providers"]
        return [p for p in found if p["connection"]]

    assert checked(ben) == []
    _done(client, client.post(CHECK, json={"by": TEST_USER, "connection": made["id"]}))
    entry = {
        "runtime": "openai",
        "host": "api.openai.com",
        "on_this_server": False,
        "default": False,
        "models": ["gpt-4.1"],
        "note": CHECKED_NOTE,
        "connection": "Lab OpenAI",
    }
    assert checked(ben) == [entry]
    assert client.delete(f"connections/{made['id']}").status_code == 204
    assert checked(ben) == [{**entry, "runtime": "fake"}]  # the runtime the check ran on
    assert checked(client.as_user("lee")) == []  # not a member of demo


def test_data_use_keeps_a_checked_host_after_the_connection_is_pointed_elsewhere(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The papers went to the host the check recorded: editing the connection's address after
    the check adds the new host and keeps the old one (#623 R1-1)."""
    hosts = {"old.example.org": ["93.184.216.34"], "new.example.org": ["93.184.216.35"]}
    monkeypatch.setattr(address, "resolve", lambda host, port: hosts[host])
    gateway = {
        "name": "Gateway",
        "kind": "openai-compatible",
        "model": "llama3.1",
        "base_url": "https://old.example.org/v1",
    }
    made = client.post("connections", json=gateway).json()
    _done(client, client.post(CHECK, json={"by": TEST_USER, "connection": made["id"]}))
    moved = {**gateway, "base_url": "https://new.example.org/v1"}
    assert client.put(f"connections/{made['id']}", json=moved).status_code == 200
    ben = client.as_user("ben", "demo")
    found = ben.get("data-use", params={"project": "demo"}).json()["providers"]
    listed = sorted((p["host"], p["note"]) for p in found if p["connection"] == "Gateway")
    assert listed == [("new.example.org", None), ("old.example.org", CHECKED_NOTE)]


def test_a_reviewer_checks_the_connection_the_review_names(
    client: ApiClient, factory: _Factory
) -> None:
    """With no model named, a reviewer's check runs on the review's own connection (its owner's
    key), and records that connection."""
    made = client.post("connections", json=OPENAI).json()
    named = client.put("projects/demo/config", json={"by": TEST_USER, "connection": made["id"]})
    assert named.status_code == 200, named.text
    ben = client.as_user("ben", "demo")  # a reviewer
    _done(ben, ben.post(CHECK, json={"by": "ben"}))
    name, options = factory.asked[-1]
    assert name == "openai" and options["api_key"] == OPENAI["api_key"]
    (check,) = client.get(CHECK).json()["checks"]
    assert (check["by"], check["model"], check["connection"], check["connection_name"]) == (
        "ben",
        "gpt-4.1",
        made["id"],
        "Lab OpenAI",
    )


def test_a_nul_in_the_model_is_refused_before_anything_is_written(
    backend: ApiBackend, client: ApiClient
) -> None:
    events = len(backend.open("demo").read("events"))
    refused = client.post(CHECK, json={"by": TEST_USER, "model": "gpt\u0000"})
    assert refused.status_code == 422 and "NUL" in refused.json()["detail"]
    assert len(backend.open("demo").read("events")) == events


def test_too_few_decisions_is_a_422_and_the_estimate_prices_the_check(
    backend: ApiBackend, factory: _Factory
) -> None:
    flow = backend.create("demo")
    _to_filter(flow, start=False, papers=PAPERS)
    flow.decide([(p, "include", "I1", "in") for p in INCLUDED], by=TEST_USER)
    client = backend.client(factory)
    refused = client.post(CHECK, json={"by": TEST_USER})
    assert refused.status_code == 422 and "at least 10" in refused.json()["detail"]
    assert client.post(CHECK, json={"by": TEST_USER, "size": 51}).status_code == 422
    estimate = client.get("projects/demo/cost-estimate", params={"run": "screening.model_check"})
    assert estimate.status_code == 200, estimate.text
    assert (estimate.json()["items"], estimate.json()["checkpoint"]) == (
        0,
        "filter",
    )  # refused below 10


def test_the_estimate_prices_the_size_asked_and_no_protocol_is_a_422(
    backend: ApiBackend, client: ApiClient
) -> None:
    url = "projects/demo/cost-estimate"
    run = "screening.model_check"
    assert client.get(url, params={"run": run}).json()["items"] == 12  # 20 asked, 12 decided
    assert client.get(url, params={"run": run, "size": 10}).json()["items"] == 10
    assert client.get(url, params={"run": run, "size": 50}).json()["items"] == 12
    assert client.get(url, params={"run": run, "size": 51}).status_code == 422
    assert client.get(url, params={"run": run, "size": 9}).status_code == 422
    other = client.get(url, params={"run": "filter", "size": 10})
    assert other.status_code == 422 and "does not take a size" in other.json()["detail"]
    backend.open("demo").update_meta(protocol_version=0)
    refused = client.post(CHECK, json={"by": TEST_USER})
    assert refused.status_code == 422 and "adopted protocol" in refused.json()["detail"]
    assert client.get(CHECK).json() == {"checks": []}


# ---- a task's own connection (#1057, #1059 R1-1, R1-5) ----


def _screening_connection(client: ApiClient) -> dict[str, Any]:
    """The review runs on gpt-4.1; screening alone on gpt-4.1-mini."""
    review = client.post("connections", json=OPENAI).json()
    cheap = client.post(
        "connections", json={**OPENAI, "name": "Cheap", "model": "gpt-4.1-mini"}
    ).json()
    body = {"by": TEST_USER, "connection": review["id"], "tasks": {"screening": cheap["id"]}}
    assert client.put("projects/demo/config", json=body).status_code == 200
    return dict(cheap)


def test_the_model_check_runs_on_the_screening_connection(
    client: ApiClient, factory: _Factory
) -> None:
    """The check measures the model screening uses, and records that connection."""
    cheap = _screening_connection(client)
    _done(client, client.post(CHECK, json={"by": TEST_USER}))
    assert factory.asked[-1][1]["model"] == "gpt-4.1-mini"
    (check,) = client.get(CHECK).json()["checks"]
    assert (check["model"], check["connection"], check["connection_name"]) == (
        "gpt-4.1-mini",
        cheap["id"],
        "Cheap",
    )


def test_a_jobs_kind_picks_its_tasks_connection_and_the_route_checks_it_first(
    client: ApiClient, factory: _Factory
) -> None:
    """The filter's job runs on screening's connection through ``run_job``; with it deleted, the
    route refuses the run before anything is queued."""
    cheap = _screening_connection(client)
    _done(client, client.post("projects/demo/checkpoints/filter/run", json={"by": TEST_USER}))
    assert {options["model"] for _, options in factory.asked} == {"gpt-4.1-mini"}
    client.delete(f"connections/{cheap['id']}")
    refused = client.post("projects/demo/checkpoints/filter/run", json={"by": TEST_USER})
    assert refused.status_code == 422 and "no longer exists" in refused.json()["detail"]
