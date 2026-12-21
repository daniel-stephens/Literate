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
        "pending": False,
        "questions_asked": 0,
        "question_limit": 10,
    }
    factory.turns = [
        FakeTurn.final(
            {
                "confirm": "Noted.",
                "confirm_quote": "",
                "why": "",
                "example": "",
                "question": "Which years?",
                "understanding": [{"label": "Topic", "value": "Multi-party QA", "quote": ""}],
                "ready": False,
            }
        )
    ]
    talked = client.post("/projects/demo/checkpoints/scoping/talk", json={"text": "Benchmarks."})
    assert talked.status_code == 200
    assert talked.json()["reply"] == "Noted. Is that right?" and talked.json()["ready"] is False
    assert talked.json()["pending"] == "Which years?"
    assert talked.json()["questions_asked"] == 1 and talked.json()["question_limit"] == 10
    assert client.get("/projects/demo/checkpoints/scoping/understanding").json() == {
        "understanding": [
            {"label": "Topic", "value": "Multi-party QA", "quote": "", "edited": False}
        ],
        "ready": False,
        "pending": True,
        "questions_asked": 1,
        "question_limit": 10,
    }
    # the person agrees: the held question is posted, once
    confirmed = client.post("/projects/demo/checkpoints/scoping/confirm")
    assert confirmed.json() == {"question": "Which years?"}
    assert client.post("/projects/demo/checkpoints/scoping/confirm").json() == {"question": None}
    assert client.get("/projects/demo/chat").json()["messages"][-1]["text"] == "Which years?"
    assert client.get("/projects/demo/checkpoints/scoping/understanding").json()["pending"] is False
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


def test_open_posts_the_opening_question_once(client: TestClient) -> None:
    first = client.post("/projects/demo/checkpoints/scoping/open")
    assert first.status_code == 200
    assert first.json()["opened"] is True
    assert first.json()["messages"][0].startswith("Let's pin down what this review should do.")
    assert client.post("/projects/demo/checkpoints/scoping/open").json() == {
        "opened": False,
        "messages": [],
    }
    messages = client.get("/projects/demo/chat").json()["messages"]
    assert [m["text"] for m in messages] == first.json()["messages"]
    assert {m["role"] for m in messages} == {"agent"}
    assert (
        client.get("/projects/demo/checkpoints/scoping/understanding").json()["questions_asked"]
        == 1
    )


def test_the_person_edits_a_line_of_the_summary(client: TestClient, factory: Factory) -> None:
    put = client.put(
        "/projects/demo/checkpoints/scoping/understanding",
        json={"by": HUMAN, "label": "Purpose", "value": "A NIST report"},
    )
    assert put.status_code == 200
    expected = [{"label": "Purpose", "value": "A NIST report", "quote": "", "edited": True}]
    assert put.json()["understanding"] == expected
    got = client.get("/projects/demo/checkpoints/scoping/understanding").json()
    assert got["understanding"] == expected
    nameless = client.put(
        "/projects/demo/checkpoints/scoping/understanding",
        json={"by": "", "label": "Purpose", "value": "x"},
    )
    assert nameless.status_code == 422


def test_talk_can_change_an_earlier_answer(client: TestClient, factory: Factory) -> None:
    client.post("/projects/demo/checkpoints/scoping/open")
    said = {
        "confirm": "Noted.",
        "confirm_quote": "",
        "question": "Next?",
        "why": "",
        "example": "",
        "understanding": [],
        "ready": False,
    }
    factory.turns = [FakeTurn.final(said), FakeTurn.final(said)]
    client.post("/projects/demo/checkpoints/scoping/talk", json={"text": "Wrong."})
    wrong = next(
        m for m in client.get("/projects/demo/chat").json()["messages"] if m["text"] == "Wrong."
    )
    changed = client.post(
        "/projects/demo/checkpoints/scoping/talk", json={"text": "Right.", "edit": wrong["time"]}
    )
    assert changed.is_success
    shown = client.get("/projects/demo/chat").json()["messages"]
    answer = next(m for m in shown if m["time"] == wrong["time"])
    assert (answer["text"], answer["edited_from"]) == ("Right.", "Wrong.")
    assert shown[-2]["text"].startswith("I changed an earlier answer to:")
    agent = next(m for m in shown if m["role"] == "agent")
    refused = client.post(
        "/projects/demo/checkpoints/scoping/talk", json={"text": "x", "edit": agent["time"]}
    )
    assert refused.status_code == 422
