"""Running scoping and the chat through the API (issue H1-4b)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.machine import AUTO_APPROVE_ENV
from literate.core.store import StoreError
from literate.runtime.base import AgentResult, AgentTask, RuntimeConfigError, ToolExecutor
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend
from tests.stages.test_scoping import EXTRACT

HUMAN = "dana"
OUTPUT: dict[str, Any] = {
    "review_question": "How are LLMs evaluated on long documents?",
    "research_questions": ["Which benchmarks are used?"],
    "questions": [{"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT}],
    "inclusion": ["Evaluates an LLM"],
    "exclusion": ["Written in a language other than English"],
    "recommendation": {"review_type": "scoping", "reason": "Mapping question."},
    "clarifying_questions": [],
}


class _NextScript(FakeRuntime):
    """A fake runtime that takes the factory's next script when it first runs: the route builds a
    runtime to check the choice, and the job builds its own and runs it (H10-5)."""

    def __init__(self, factory: Factory, tracker: CostTracker) -> None:
        super().__init__([], tracker)
        self._factory: Factory | None = factory

    def run(self, task: Any, tools: Any) -> Any:
        if self._factory is not None:
            self._script = self._factory.scripts.pop(0)
            self._factory = None
        return super().run(task, tools)


class Factory:
    """Hands out fake runtimes playing the next script; records the names asked for."""

    def __init__(self) -> None:
        self.scripts: list[list[FakeTurn]] = []
        self.asked: list[str] = []
        self.runtime: Any = None

    def __call__(self, name: str, tracker: CostTracker) -> Any:
        self.asked.append(name)
        if name == "nope":
            raise ValueError("unknown runtime 'nope'")
        if name == "nokey":
            raise RuntimeConfigError("OPENAI_API_KEY is not set")
        if name == "bug":
            raise TypeError("unexpected keyword")
        if self.runtime is not None:
            return self.runtime
        return _NextScript(self, tracker)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")


@pytest.fixture
def factory() -> Factory:
    return Factory()


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, factory: Factory) -> TestClient:
    client = backend.client(factory, raise_server_exceptions=False)
    created = client.post(
        "/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"}
    )
    assert created.status_code == 201
    assert client.post("/projects/demo/checkpoints/project/approve", json={"by": HUMAN}).is_success
    return client


def _wait(client: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(500):
        state = client.get(f"/projects/demo/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_run_scoping_as_a_job(
    backend: ApiBackend, client: TestClient, factory: Factory, tmp_path: Path
) -> None:
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    started = client.post("/projects/demo/checkpoints/scoping/run", json={"request": "be brief"})
    assert started.status_code == 202
    job = _wait(client, started.json()["job_id"])
    assert job["state"] == "done"
    assert job["result"]["ok"] is True and job["result"]["protocol_version"] == 1
    assert job["result"]["stop_reason"] == "completed"
    assert client.get("/projects/demo").json()["status"] == "awaiting_review"
    # the route and start_job (#990) check the choice; the job builds its own
    assert factory.asked == ["fake", "fake", "fake"]
    kinds = [e.kind for e in backend.open("demo").read("events")]
    assert "job.queued" in kinds and "job.done" in kinds and "agent.run" in kinds


def test_failed_run_is_reported(client: TestClient, factory: Factory) -> None:
    factory.scripts.append([FakeTurn.failure("HTTP 500")])
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    job = _wait(client, job_id)
    assert job["state"] == "done"  # the job ran; the checkpoint failed
    assert job["result"]["ok"] is False and job["result"]["reason"] == "error: HTTP 500"
    status = client.get("/projects/demo").json()
    assert status["status"] == "failed"
    assert status["failure_reason"] == "error: HTTP 500"  # the page can show why after a reload


def test_run_refusals_write_nothing(
    backend: ApiBackend, client: TestClient, factory: Factory, tmp_path: Path
) -> None:
    store = backend.open("demo")
    store.add_file("empty.txt", b"\n")
    events = len(store.read("events"))
    cases = [
        ({"question_files": ["missing.txt"]}, 422, "missing.txt"),
        ({"question_files": ["empty.txt"]}, 422, "no questions"),
        ({"runtime": "nope"}, 422, "unknown runtime"),
        ({"runtime": "nokey"}, 422, "OPENAI_API_KEY"),
    ]
    unapproved = client.post(
        "/projects", json={"slug": "fresh", "name": "Fresh", "review_type": "scoping"}
    )
    assert unapproved.status_code == 201
    early = client.post("/projects/fresh/checkpoints/scoping/run", json={})
    assert early.status_code == 409 and "at project" in early.json()["detail"]
    for body, code, message in cases:
        response = client.post("/projects/demo/checkpoints/scoping/run", json=body)
        assert response.status_code == code and message in response.json()["detail"], body
    assert len(backend.open("demo").read("events")) == events
    bug = client.post("/projects/demo/checkpoints/scoping/run", json={"runtime": "bug"})
    assert bug.status_code == 500  # a programming error is not dressed up as a user error
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    _wait(client, client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"])
    again = client.post("/projects/demo/checkpoints/scoping/run", json={})
    assert again.status_code == 409 and "awaiting_review" in again.json()["detail"]


class _Blocking:
    """A runtime that waits until released, so the test can act while a run is in progress."""

    name = "blocking"

    def __init__(self, output: dict[str, Any]) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self._output = output

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        self.started.set()
        assert self.release.wait(5)
        return AgentResult(
            output=self._output, model="fake-1", runtime=self.name, stop_reason="completed"
        )


def test_nothing_else_while_a_run_is_in_progress(client: TestClient, factory: Factory) -> None:
    blocking = _Blocking(OUTPUT)
    factory.runtime = blocking
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    assert blocking.started.wait(5)
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "running"
    assert client.get("/projects/demo").json()["status"] == "drafting"  # reads still answer
    for method, path, body in (
        ("post", "/projects/demo/checkpoints/scoping/run", {}),
        ("post", "/projects/demo/chat", {"text": "hi"}),
        ("post", "/projects/demo/checkpoints/scoping/approve", {"by": HUMAN}),
        ("post", "/projects/demo/checkpoints/scoping/send-back", {"by": HUMAN, "note": "x"}),
        (
            "put",
            "/projects/demo/checkpoints/scoping/protocol",
            {"by": HUMAN, "text": "review_question: x\nquestions:\n- {id: Q1, text: y}\n"},
        ),
    ):
        response = getattr(client, method)(path, json=body)
        assert response.status_code == 409, path
        assert "in progress" in response.json()["detail"], path
    blocking.release.set()
    assert _wait(client, job_id)["result"]["ok"] is True
    factory.runtime = None
    sent = client.post(
        "/projects/demo/checkpoints/scoping/send-back", json={"by": HUMAN, "note": "add cost"}
    )
    assert sent.status_code == 200  # free again


def test_jobs_unknown(client: TestClient) -> None:
    assert client.get("/projects/demo/jobs/job-9999").status_code == 404
    assert client.get("/projects/ghost/jobs/job-0001").status_code == 404


def test_chat(client: TestClient, factory: Factory, tmp_path: Path) -> None:
    factory.scripts.append([FakeTurn.final({"reply": "Scoping is next."})])
    reply = client.post("/projects/demo/chat", json={"text": "where are we?"})
    assert reply.status_code == 200
    assert reply.json() == {
        "ok": True,
        "reply": "Scoping is next.",
        "proposed": None,
        "stop_reason": "completed",
        "reason": None,
        "cost_usd": 0.0,
    }
    action = {"kind": "run", "checkpoint": "scoping", "request": "add cost"}
    factory.scripts.append([FakeTurn.final({"reply": "I can draft it.", "action": action})])
    proposed = client.post("/projects/demo/chat", json={"text": "draft it"}).json()["proposed"]
    assert proposed["command"] == "literate run demo scoping --request='add cost'"
    assert client.get("/projects/demo").json()["status"] == "not_started"  # never acts
    factory.scripts.append([FakeTurn.failure("HTTP 500")])
    failed = client.post("/projects/demo/chat", json={"text": "hello"})
    assert failed.status_code == 200 and failed.json()["ok"] is False
    assert failed.json()["reason"] == "error: HTTP 500"
    messages = client.get("/projects/demo/chat").json()["messages"]
    assert [m["role"] for m in messages][-2:] == ["user", "system"]


def test_chat_refusals(
    backend: ApiBackend, client: TestClient, factory: Factory, tmp_path: Path
) -> None:
    assert client.post("/projects/demo/chat", json={"text": "  "}).status_code == 422
    assert client.post("/projects/demo/chat", json={"text": "x" * 5000}).status_code == 422
    assert (
        client.post("/projects/demo/chat", json={"text": "hi", "runtime": "nope"}).status_code
        == 422
    )
    backend.store_type.create(tmp_path, "bare", "Bare", "scoping")  # no brief
    backend.own("bare")
    factory.scripts.append([FakeTurn.final({"reply": "never used"})])
    no_brief = client.post("/projects/bare/chat", json={"text": "hi"})
    assert no_brief.status_code == 409 and "no brief" in no_brief.json()["detail"]
    assert backend.open("demo").read("chat") == []
    nul = client.post("/projects/demo/chat", json={"text": "a\u0000b"})  # before any paid call
    assert nul.status_code == 422 and "NUL" in nul.json()["detail"]
    assert backend.open("demo").read("chat") == []


def test_a_chat_turn_that_fails_after_the_call_keeps_its_cost_and_run(
    backend: ApiBackend, client: TestClient, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The paid call is made under the write lock; a write after it that fails is a 500, but
    the call's cost and its ``agent.run`` are kept (nothing is rolled back on Django)."""
    store_type: Any = backend.store_type
    real = store_type.append

    def failing_reply(self: Any, log: Any, record: Any) -> None:
        if log == "chat" and getattr(record, "role", "") == "agent":
            raise StoreError("the disk is full")
        real(self, log, record)

    monkeypatch.setattr(store_type, "append", failing_reply)
    factory.scripts.append([FakeTurn.final({"reply": "never shown"})])
    failed = client.post("/projects/demo/chat", json={"text": "where are we?"})
    assert failed.status_code == 500 and failed.json() == {"detail": "the disk is full"}
    monkeypatch.undo()
    store = backend.open("demo")
    assert len(store.read("costs")) == 1
    assert [e.stage for e in store.read("events") if e.kind == "agent.run"] == ["chat"]
    assert [m.role for m in store.read("chat")] == ["user"]


def test_job_is_running_until_writes_are_accepted(
    backend: ApiBackend, client: TestClient, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hold the job.done write: in that window writes are refused and the job says running."""
    holding = threading.Event()
    release = threading.Event()
    store_type: Any = backend.store_type
    real = store_type.append

    def slow_done(self: Any, log: Any, record: Any) -> None:
        if getattr(record, "kind", "") == "job.done":
            holding.set()
            assert release.wait(5)
        real(self, log, record)

    monkeypatch.setattr(store_type, "append", slow_done)
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    assert holding.wait(5)  # the outcome is stored; job.done is being written
    refused = client.post(
        "/projects/demo/checkpoints/scoping/send-back", json={"by": HUMAN, "note": "add cost"}
    )
    assert refused.status_code == 409 and "in progress" in refused.json()["detail"]
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "running"
    release.set()
    assert _wait(client, job_id)["state"] == "done"
    sent = client.post(
        "/projects/demo/checkpoints/scoping/send-back", json={"by": HUMAN, "note": "add cost"}
    )
    assert sent.status_code == 200  # done means writes are accepted
