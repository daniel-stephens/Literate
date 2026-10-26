"""Scoping as a conversation over HTTP (H1-8a): talk, the summary so far, and revise."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.runtime.fake import FakeTurn
from tests.api.test_explore_api import HUMAN, Factory, _wait
from tests.stages.test_scoping import _output as scoping_output


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")


@pytest.fixture
def factory() -> Factory:
    return Factory()


@pytest.fixture
def client(tmp_path: Path, factory: Factory) -> TestClient:
    client = TestClient(create_app(tmp_path, runtime_factory=factory))
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    assert client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN}).is_success
    return client


def test_talk_then_draft_then_revise(client: TestClient, factory: Factory) -> None:
    assert client.get("/projects/demo/checkpoints/scoping/understanding").json() == {
        "understanding": [],
        "ready": False,
        "questions_asked": 0,
        "question_limit": 10,
    }
    factory.turns = [
        FakeTurn.final(
            {
                "confirm": "Noted.",
                "question": "Which years?",
                "understanding": [{"label": "Topic", "value": "Multi-party QA"}],
                "ready": False,
            }
        )
    ]
    talked = client.post("/projects/demo/checkpoints/scoping/talk", json={"text": "Benchmarks."})
    assert talked.status_code == 200
    assert talked.json()["reply"] == "Noted.\n\nWhich years?" and talked.json()["ready"] is False
    assert talked.json()["questions_asked"] == 1 and talked.json()["question_limit"] == 10
    assert client.get("/projects/demo/checkpoints/scoping/understanding").json() == {
        "understanding": [{"label": "Topic", "value": "Multi-party QA"}],
        "ready": False,
        "questions_asked": 1,
        "question_limit": 10,
    }
    assert client.get("/projects/demo").json()["status"] == "not_started"

    factory.turns = [FakeTurn.final(scoping_output())]
    run = client.post("/projects/demo/checkpoints/scoping/run", json={"request": "Draft it."})
    assert _wait(client, run.json()["job_id"])["result"]["protocol_version"] == 1
    refused = client.post("/projects/demo/checkpoints/scoping/talk", json={"text": "more"})
    assert refused.status_code == 409 and "revise the draft" in refused.json()["detail"]

    factory.turns = [FakeTurn.final(scoping_output(review_question="Revised?"))]
    revised = client.post(
        "/projects/demo/checkpoints/scoping/revise", json={"by": HUMAN, "text": "Add 2019."}
    )
    assert revised.status_code == 202
    assert _wait(client, revised.json()["job_id"])["result"]["protocol_version"] == 2
    assert client.get("/projects/demo").json()["status"] == "awaiting_review"


def test_revise_refusals(client: TestClient, factory: Factory) -> None:
    early = client.post(
        "/projects/demo/checkpoints/scoping/revise", json={"by": HUMAN, "text": "Add 2019."}
    )
    assert early.status_code == 409 and "awaiting review" in early.json()["detail"]
    blank = client.post(
        "/projects/demo/checkpoints/scoping/revise", json={"by": HUMAN, "text": " "}
    )
    assert blank.status_code == 422
    assert (
        client.post("/projects/demo/checkpoints/scoping/talk", json={"text": " "}).status_code
        == 422
    )
