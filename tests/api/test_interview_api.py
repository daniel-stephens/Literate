"""Scoping as a conversation over HTTP (H1-8a): talk, the summary so far, and revise."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from literate.runtime.fake import FakeTurn
from literate_server import members
from tests.api.backends import TEST_USER, ApiBackend
from tests.api.test_explore_api import HUMAN, Factory, _wait
from tests.stages.test_scoping import _output as scoping_output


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


def test_talk_then_draft_then_revise(
    backend: ApiBackend, client: TestClient, factory: Factory
) -> None:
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
                "asked_for_view": False,
                "confirm_quote": "Benchmarks",
                "question": "Which years?",
                "why": "Years bound the search.",
                "example": "2020 to date.",
                "understanding": [
                    {"label": "Topic", "value": "Multi-party QA", "quote": "benchmarks"}
                ],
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
            {"label": "Topic", "value": "Multi-party QA", "quote": "Benchmarks", "edited": False}
        ],
        "ready": False,
        "pending": True,
        "questions_asked": 1,
        "question_limit": 10,
    }
    # the person agrees: their yes and the held question are posted, once, in their name
    confirmed = client.post("/projects/demo/checkpoints/scoping/confirm", json={"by": "someone"})
    assert confirmed.status_code == 200 and confirmed.json() == {"question": "Which years?"}
    again = client.post("/projects/demo/checkpoints/scoping/confirm", json={"by": HUMAN})
    assert again.json() == {"question": None}
    messages = client.get("/projects/demo/chat").json()["messages"]
    assert [(m["role"], m["text"]) for m in messages[-2:]] == [
        ("user", "Yes, that's right."),
        ("agent", "Which years?"),
    ]
    # the question explains itself; the restatement's quote is left off here, since it would only
    # repeat the person's whole message
    assert (messages[-1]["why"], messages[-1]["example"]) == (
        "Years bound the search.",
        "2020 to date.",
    )
    assert messages[-3]["text"] == "Noted. Is that right?" and messages[-3]["quote"] is None
    assert client.get("/projects/demo/checkpoints/scoping/understanding").json()["pending"] is False
    events = backend.open("demo").read("events")
    assert [e.by for e in events if e.kind == "scoping.confirmed"] == [TEST_USER]  # the session's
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
    understood = client.get("/projects/demo/checkpoints/scoping/understanding").json()
    assert understood["questions_asked"] == 1 and understood["understanding"] == []


def test_a_read_only_member_cannot_open_the_chat(backend: ApiBackend, client: TestClient) -> None:
    backend.own("demo", "rita", members.READ_ONLY)
    refused = backend.client(user="rita").post("/projects/demo/checkpoints/scoping/open")
    assert refused.status_code == 403
    assert client.get("/projects/demo/chat").json()["messages"] == []


def _scripted(question: str, **understood: str) -> FakeTurn:
    items = [{"label": k.capitalize(), "value": v, "quote": ""} for k, v in understood.items()]
    return FakeTurn.final(
        {
            "confirm": "Noted.",
            "asked_for_view": False,
            "confirm_quote": "",
            "question": question,
            "why": "",
            "example": "",
            "understanding": items,
            "ready": False,
        }
    )


def test_the_person_edits_a_line_of_the_summary(
    backend: ApiBackend, client: TestClient, factory: Factory
) -> None:
    url = "/projects/demo/checkpoints/scoping/understanding"
    factory.turns = [_scripted("Which years?", purpose="Blog post")]
    client.post("/projects/demo/checkpoints/scoping/talk", json={"text": "A blog post."})
    put = client.put(url, json={"by": "someone", "label": "Purpose", "value": "A NIST report"})
    assert put.status_code == 200
    line = {"label": "Purpose", "value": "A NIST report", "quote": "", "edited": True}
    assert put.json() == {"understanding": [line]}
    shown = client.get(url).json()
    assert shown["understanding"] == [line] and shown["pending"] is True
    events = [e for e in backend.open("demo").read("events") if e.kind == "scoping.summary_edited"]
    assert [(e.by, e.data["previous"]) for e in events] == [(TEST_USER, "Blog post")]
    # refusals: no label, nothing to remove, a NUL, a read-only member
    assert client.put(url, json={"by": HUMAN, "label": " ", "value": "x"}).status_code == 422
    assert client.put(url, json={"by": HUMAN, "label": "Years", "value": ""}).status_code == 422
    assert client.put(url, json={"by": HUMAN, "label": "A\x00", "value": "x"}).status_code == 422
    backend.own("demo", "rita", members.READ_ONLY)
    reader = backend.client(user="rita")
    assert reader.put(url, json={"by": "rita", "label": "Years", "value": "x"}).status_code == 403
    assert client.get(url).json()["understanding"] == [line]


def test_talk_can_change_an_earlier_answer(
    backend: ApiBackend, client: TestClient, factory: Factory
) -> None:
    talk = "/projects/demo/checkpoints/scoping/talk"
    factory.turns = [_scripted("Which years?")]
    client.post(talk, json={"text": "A blog post."})
    first = client.get("/projects/demo/chat").json()["messages"][0]
    assert (first["text"], first["edited_from"]) == ("A blog post.", None)
    factory.turns = [_scripted("Which years?", purpose="NIST report")]
    changed = client.post(talk, json={"text": "A NIST report.", "edit": first["time"]})
    assert changed.status_code == 200 and changed.json()["ok"] is True
    messages = client.get("/projects/demo/chat").json()["messages"]
    assert (messages[0]["text"], messages[0]["edited_from"]) == ("A NIST report.", "A blog post.")
    assert messages[-2]["text"] == (
        "I changed my earlier answer \u201cA blog post.\u201d to: \u201cA NIST report.\u201d"
    )
    events = [e for e in backend.open("demo").read("events") if e.kind == "scoping.answer_edited"]
    assert [(e.by, e.data["previous"]) for e in events] == [(TEST_USER, "A blog post.")]
    # the agent's message, or no message at that time, is not an answer to change
    agent = next(m for m in messages if m["role"] == "agent")
    for when in (agent["time"], "2001-01-01T00:00:00Z"):
        refused = client.post(talk, json={"text": "x", "edit": when})
        assert refused.status_code == 422 and "no answer of yours" in refused.json()["detail"]
    assert len(client.get("/projects/demo/chat").json()["messages"]) == len(messages)
