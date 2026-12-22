"""The Django server's jobs (H10-5): run by the Celery worker, their state in Postgres, a job cut
off by a stopped worker recorded as failed, and several web processes that agree."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from literate.api.jobs import CUT_OFF
from literate.core.jobs import JOB_FAILED, JOB_QUEUED, JOB_STARTED, JobEnv, job_kind
from literate.core.machine import StageMachine
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_run import (  # noqa: F401  (fixtures)
    HUMAN,
    OUTPUT,
    Factory,
    _wait,
    client,
    factory,
)

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.parametrize("backend", ["django"], indirect=True)
_GATE = threading.Event()


class WorkerStopped(BaseException):
    """What the worker process dying looks like to the job: nothing after it runs."""


@job_kind("test.server-wait")
def _wait_for_the_gate(env: JobEnv, args: dict[str, Any]) -> str:
    assert _GATE.wait(10)
    return "waited"


def _job_events(backend: ApiBackend) -> list[tuple[str, dict[str, Any]]]:
    return [(e.kind, e.data) for e in backend.open("demo").read("events") if e.kind[:4] == "job."]


def _lose_messages(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Messages to the worker are lost: the jobs stay queued (the test runs them itself)."""
    from literate_server import jobs

    sent: list[int] = []
    monkeypatch.setattr(jobs.run, "delay", sent.append)
    return sent


def test_two_api_instances_agree_on_a_run_and_its_status(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
) -> None:
    """Two web processes: what one starts, the other refuses writes for and reports."""
    other = backend.client()

    def start(slug: str) -> dict[str, Any]:
        from literate.api.projects import start_job

        ctx = other.context
        with ctx.writing(slug):
            return start_job(ctx, ctx.store(slug), "wait", "test.server-wait", {}, stage="scoping")

    other.add_route("POST", "/start/{slug}", start)
    _GATE.clear()
    job_id = other.post("/start/demo").json()["job_id"]
    for server in (client, other):
        assert server.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "running"
        refused = server.put(
            "/projects/demo/checkpoints/scoping/protocol", json={"by": HUMAN, "text": "x"}
        )
        assert refused.status_code == 409 and "in progress" in refused.json()["detail"]
    _GATE.set()
    assert _wait(other, job_id) == _wait(client, job_id)
    assert _wait(other, job_id)["result"] == "waited"
    assert other.get("/projects/demo/jobs/job-0099").status_code == 404


def test_a_job_cut_off_by_a_stopped_worker_is_failed_and_can_run_again(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs

    sent = _lose_messages(monkeypatch)

    turns: list[Any] = []

    def refused_then_stops(messages: Any) -> FakeTurn:
        turns.append(messages)
        if len(turns) > 1:
            raise WorkerStopped
        return FakeTurn.final({"not": "a protocol"})

    # a paid turn whose output is refused, then the worker stops while the agent corrects it
    factory.scripts.append(refused_then_stops)  # type: ignore[arg-type]
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    with pytest.raises(WorkerStopped):
        jobs.execute(sent[0])
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "running"
    assert client.get("/projects/demo").json()["status"] == "drafting"

    assert jobs.recover() == [f"demo/{job_id}"]  # the worker starts again
    assert jobs.recover() == []  # once
    job = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert job == {"job_id": job_id, "state": "failed", "result": None, "error": CUT_OFF}
    started = {"job_id": job_id, "name": "run scoping"}
    assert _job_events(backend) == [
        (JOB_QUEUED, started),
        (JOB_STARTED, started),
        (JOB_FAILED, {**started, "error": CUT_OFF}),
    ]
    store = backend.open("demo")
    machine = StageMachine(store)
    assert (machine.status, machine.failure_reason()) == ("failed", CUT_OFF)
    assert len(store.read("costs")) == 1  # the paid turn before the cut is kept

    monkeypatch.undo()  # the worker runs the next one
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    again = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    assert again == "job-0002"
    assert _wait(client, again)["state"] == "done"
    assert client.get("/projects/demo").json()["status"] == "awaiting_review"


def test_a_queued_job_is_sent_again_and_runs_once(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs

    sent = _lose_messages(monkeypatch)
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    assert jobs.recover() == []  # nothing was running; the queued job is sent again
    assert sent == [sent[0], sent[0]]
    jobs.execute(sent[0])
    jobs.execute(sent[0])  # a second message for it: the job is no longer queued
    assert _wait(client, job_id)["state"] == "done"
    kinds = [kind for kind, _ in _job_events(backend)]
    assert kinds == ["job.queued", "job.started", "job.done"]


def test_a_job_that_cannot_be_queued_is_failed_and_frees_the_project(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs

    def no_broker(pk: int) -> None:
        raise ConnectionError("redis is not reachable")

    monkeypatch.setattr(jobs.run, "delay", no_broker)
    assert client.post("/projects/demo/checkpoints/scoping/run", json={}).status_code == 500
    error = "the job could not be queued: redis is not reachable"
    assert _job_events(backend)[-1] == (
        JOB_FAILED,
        {"job_id": "job-0001", "name": "run scoping", "error": error},
    )
    assert client.get("/projects/demo/jobs/job-0001").json()["state"] == "failed"
    edited = client.put(
        "/projects/demo/checkpoints/scoping/protocol", json={"by": HUMAN, "text": "x"}
    )
    assert edited.status_code != 409


def test_an_unknown_kind_writes_nothing(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    from literate_server.jobs import CeleryJobs

    store = backend.open("demo")
    with pytest.raises(KeyError, match="no job kind"):
        CeleryJobs(tmp_path).start(store, "bad", "no.such-kind", {}, stage="scoping")
    assert not [e for e in store.read("events") if e.kind == JOB_QUEUED]


def test_the_web_image_runs_several_processes(backend: ApiBackend) -> None:
    """No request depends on one process now, so the image and the dev stack run two."""
    compose = (ROOT / "compose.dev.yaml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for text in (compose, dockerfile):
        assert re.search(r"--workers \"?\$\{LITERATE_WEB_WORKERS:-2\}", text), text
    assert re.search(r"^  worker:\n", compose, re.MULTILINE)
    assert "celery -A literate_server.celery worker" in compose
