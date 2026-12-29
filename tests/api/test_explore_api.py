"""Explore, directions, drafting a direction and accepting a suggestion over HTTP (H1-6)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend
from tests.core.test_directions import STORED_WITH_PILOTS
from tests.stages.test_explore import _directions
from tests.stages.test_scoping import _output as scoping_output

HUMAN = "dana"


class Factory:
    def __init__(self) -> None:
        self.turns: list[FakeTurn] = []
        self.tasks: list[Any] = []

    def __call__(self, name: str, tracker: CostTracker, **options: Any) -> Any:
        runtime = FakeRuntime(list(self.turns), tracker)
        self.tasks = runtime.tasks
        return runtime


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")


@pytest.fixture
def factory() -> Factory:
    return Factory()


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, factory: Factory) -> TestClient:
    client = backend.client(factory)
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    assert client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN}).is_success
    return client


def _wait(client: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(500):
        state = client.get(f"/projects/demo/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_explore_then_draft_a_direction(client: TestClient, factory: Factory) -> None:
    assert client.get("/projects/demo/checkpoints/scoping/directions").json() == {
        "version": None,
        "directions": [],
    }
    factory.turns = [FakeTurn.final(_directions())]
    started = client.post(
        "/projects/demo/checkpoints/scoping/explore", json={"request": "not sure"}
    )
    assert started.status_code == 202
    assert _wait(client, started.json()["job_id"])["result"]["ok"] is True
    found = client.get("/projects/demo/checkpoints/scoping/directions").json()
    assert found["version"] == 1 and found["request"] == "not sure"
    assert found["directions"][0]["pilot"] is None  # no pilot search since #974
    assert found["directions"][0]["query"]
    assert client.get("/projects/demo").json()["status"] == "not_started"  # advice only

    factory.turns = [FakeTurn.final(scoping_output())]
    drafted = client.post("/projects/demo/checkpoints/scoping/directions/D2/draft", json={})
    assert drafted.status_code == 202
    assert _wait(client, drafted.json()["job_id"])["result"]["protocol_version"] == 1
    assert "How is angle 2 studied?" in factory.tasks[0].messages[0].content
    assert client.get("/projects/demo").json()["status"] == "awaiting_review"
    again = client.post("/projects/demo/checkpoints/scoping/directions/D1/draft", json={})
    assert again.status_code == 409  # a draft awaits review: send it back first


def test_directions_stored_with_pilots_read_and_draft(
    backend: ApiBackend, client: TestClient, factory: Factory
) -> None:
    backend.open("demo").write_version("directions", STORED_WITH_PILOTS)  # from before #974
    found = client.get("/projects/demo/checkpoints/scoping/directions").json()
    assert found["version"] == 1 and found["directions"][0]["pilot"]["total"] == 2000
    factory.turns = [FakeTurn.final(scoping_output())]
    drafted = client.post("/projects/demo/checkpoints/scoping/directions/D1/draft", json={})
    assert drafted.status_code == 202
    assert _wait(client, drafted.json()["job_id"])["result"]["protocol_version"] == 1


def test_unknown_direction(client: TestClient, factory: Factory) -> None:
    assert (
        client.post("/projects/demo/checkpoints/scoping/directions/D1/draft", json={}).status_code
        == 404
    )
    factory.turns = [FakeTurn.final(_directions(2))]
    _wait(
        client, client.post("/projects/demo/checkpoints/scoping/explore", json={}).json()["job_id"]
    )
    assert (
        client.post("/projects/demo/checkpoints/scoping/directions/D9/draft", json={}).status_code
        == 404
    )


def test_explore_only_at_scoping(backend: ApiBackend, tmp_path: Path, factory: Factory) -> None:
    client = backend.client(factory)
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    assert client.post("/projects/demo/checkpoints/scoping/explore", json={}).status_code == 409


def test_accept_a_suggestion(client: TestClient, factory: Factory) -> None:
    factory.turns = [
        FakeTurn.final(
            scoping_output(suggestions={"exclusion": ["Only a model card", "A survey only"]})
        )
    ]
    _wait(client, client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"])
    accepted = client.post(
        "/projects/demo/checkpoints/scoping/suggestions/S1/accept", json={"by": HUMAN}
    )
    assert accepted.json() == {"protocol_version": 2, "status": "awaiting_review"}
    view = client.get("/projects/demo/checkpoints/scoping").json()
    assert "Only a model card" in view["text"] and "id: S1" not in view["text"]
    missing = client.post(
        "/projects/demo/checkpoints/scoping/suggestions/S1/accept", json={"by": HUMAN}
    )
    assert missing.status_code == 422
    agent = client.as_user("agent", "demo").post(
        "/projects/demo/checkpoints/scoping/suggestions/S2/accept", json={"by": "agent"}
    )
    assert agent.status_code == 409
