"""The Django server's jobs (H10-5): run by the Celery worker, their state in Postgres, a job cut
off by a stopped worker recorded as failed, and several web processes that agree."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.api import jobs as api_jobs
from literate.api.jobs import CUT_OFF
from literate.core import jobs as core_jobs
from literate.core.jobs import JOB_DONE, JOB_FAILED, JOB_QUEUED, JOB_STARTED, JobEnv, job_kind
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
        # the status names the job, so the page can hold its buttons back (#953)
        running = {"job_id": job_id, "name": "wait", "stage": "scoping"}
        assert server.get("/projects/demo").json()["job"] == running
    _GATE.set()
    assert _wait(other, job_id) == _wait(client, job_id)
    assert client.get("/projects/demo").json()["job"] is None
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


def _dead_pid() -> int:
    child = subprocess.run(
        [sys.executable, "-c", "import os; print(os.getpid())"],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(child.stdout)


def _start_and_stop(api: TestClient, runtimes: Factory, sent: list[int], worker: str) -> str:
    """Start a scoping run whose process stops mid-job, as ``worker``; the job id."""

    def stops(messages: Any) -> FakeTurn:
        raise WorkerStopped

    runtimes.scripts.append(stops)  # type: ignore[arg-type]
    job_id: str = api.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    from literate_server import jobs

    with pytest.raises(WorkerStopped):
        jobs.execute(sent[-1], worker=worker)
    return job_id


def test_a_job_whose_pool_process_died_is_failed_while_the_worker_runs_on(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs

    host = socket.gethostname()
    sent = _lose_messages(monkeypatch)
    alive = _start_and_stop(client, factory, sent, f"{host}:{os.getpid()}")
    assert jobs.reap_lost(host) == []  # its process is alive: still running
    assert jobs.reap_lost("another-host") == []
    jobs._on_worker_ready()  # clears it (a restart), so the next job can start
    dead = _start_and_stop(client, factory, sent, f"{host}:{_dead_pid()}")
    assert (alive, dead) == ("job-0001", "job-0002")
    assert jobs.reap_lost(host) == ["demo/job-0002"]
    job = client.get("/projects/demo/jobs/job-0002").json()
    assert (job["state"], job["error"]) == ("failed", CUT_OFF)
    machine = StageMachine(backend.open("demo"))
    assert (machine.status, machine.failure_reason()) == ("failed", CUT_OFF)
    assert m_worker(dead).startswith(f"{host}:")


def m_worker(job_id: str) -> str:
    from literate_server.store import models as m

    worker = m.JobRow.objects.get(job_id=job_id).worker
    assert worker
    return worker


def test_one_project_that_cannot_be_recovered_does_not_stop_the_others(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    first = _start_and_stop(client, factory, sent, "")
    row = m.JobRow.objects.get(job_id=first)
    second = m.JobRow.objects.create(
        project=row.project,
        job_id="job-0099",
        kind=row.kind,
        name="run scoping",
        stage="scoping",
        args=row.args,
        files_dir=row.files_dir,
        state=jobs.RUNNING,
    )
    queued = m.JobRow.objects.create(
        project=row.project,
        job_id="job-0100",
        kind=row.kind,
        name="run scoping",
        stage="scoping",
        args=row.args,
        files_dir=row.files_dir,
        state=jobs.QUEUED,
    )
    calls: list[str] = []

    def broken_first(store: Any, kind: str, job_id: str, *rest: Any) -> None:
        calls.append(job_id)
        if job_id == first:
            raise RuntimeError("a corrupt project")

    monkeypatch.setattr(jobs, "record_cut_off", broken_first)
    assert jobs.recover() == [f"demo/{first}", "demo/job-0099"]
    assert calls == [first, "job-0099"]
    states = {r.job_id: r.state for r in m.JobRow.objects.filter(project=row.project)}
    assert states == {first: "failed", second.job_id: "failed", queued.job_id: "queued"}
    assert sent[-1] == queued.pk  # the queued job is still sent again


def test_a_job_that_ended_before_its_row_did_is_closed_as_it_ended(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    jobs.execute(sent[0])
    m.JobRow.objects.filter(job_id=job_id).update(state=jobs.RUNNING)  # stopped before the save
    assert jobs.recover() == []
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "done"
    assert [kind for kind, _ in _job_events(backend)] == [JOB_QUEUED, JOB_STARTED, JOB_DONE]


@job_kind("test.nul-error")
def _fails_with_a_nul(env: JobEnv, args: dict[str, Any]) -> None:
    raise ValueError("bad\x00text")


def test_an_end_that_cannot_be_written_at_first_is_written_on_a_new_connection(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    m.JobRow.objects.filter(job_id=job_id).update(kind="test.nul-error")
    real_save = m.JobRow.save
    saves: list[int] = []

    def drops_once(self: Any, *args: Any, **kwargs: Any) -> None:
        saves.append(1)
        if len(saves) == 2:  # the first save of the job's end (the first is taking the row)
            raise ConnectionError("the database connection dropped")
        real_save(self, *args, **kwargs)

    monkeypatch.setattr(m.JobRow, "save", drops_once)
    jobs.execute(sent[0])
    job = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert (job["state"], job["error"]) == ("failed", "ValueError: badtext")
    ends = [data for kind, data in _job_events(backend) if kind == JOB_FAILED]
    assert ends == [{"job_id": job_id, "name": "run scoping", "error": "ValueError: badtext"}]


def test_recovery_runs_when_the_worker_and_its_pool_processes_start(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate_server import jobs

    calls: list[str] = []
    monkeypatch.setattr(jobs, "recover", lambda: calls.append("recover"))
    monkeypatch.setattr(jobs, "reap_lost", lambda host: calls.append(host))
    jobs._on_worker_ready()
    from celery.signals import worker_process_init

    worker_process_init.send(sender=None)
    assert calls == ["recover", socket.gethostname()]


def test_an_end_that_cannot_be_written_for_long_is_failed_by_the_next_job_of_its_process(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    monkeypatch.setattr(jobs, "RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(jobs, "LATE_RETRIES", 0)  # no late end here: the next job finds the row
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    first = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    tries: list[str] = []

    def database_away(*args: Any, **kwargs: Any) -> None:
        tries.append("x")
        raise ConnectionError("the database is restarting")

    real_save, real_ending = m.JobRow.save, jobs._ending
    monkeypatch.setattr(jobs, "_ending", database_away)
    taken: list[int] = []

    def save_after_taking(self: Any, *args: Any, **kwargs: Any) -> None:
        if taken:
            database_away()
        taken.append(1)
        real_save(self, *args, **kwargs)

    monkeypatch.setattr(m.JobRow, "save", save_after_taking)
    with pytest.raises(ConnectionError):
        jobs.execute(sent[0], worker="host:1:1")
    assert len(tries) == 8  # four tries of the event, four of the row
    assert client.get(f"/projects/demo/jobs/{first}").json()["state"] == "running"
    edited = client.put(
        "/projects/demo/checkpoints/scoping/protocol", json={"by": HUMAN, "text": "x"}
    )
    assert edited.status_code == 409  # the project is still busy
    monkeypatch.setattr(m.JobRow, "save", real_save)
    monkeypatch.setattr(jobs, "_ending", real_ending)

    # the same process takes its next job (another project's): the stale row is failed first
    other = {"slug": "other", "name": "Other", "review_type": "scoping"}
    assert client.post("/projects", json=other).status_code == 201
    approved = client.post("/projects/other/checkpoints/project/approve", json={"by": HUMAN})
    assert approved.is_success
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    assert client.post("/projects/other/checkpoints/scoping/run", json={}).status_code == 202
    jobs.execute(sent[-1], worker="host:1:1")
    job = client.get(f"/projects/demo/jobs/{first}").json()
    assert (job["state"], job["error"]) == ("failed", CUT_OFF)
    assert client.get("/projects/other/jobs/job-0001").json()["state"] == "done"


def test_a_job_that_lost_its_database_fails_the_checkpoint_it_drafted(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import OperationalError

    from literate_server import jobs

    sent = _lose_messages(monkeypatch)

    def connection_drops(env: JobEnv, args: dict[str, Any]) -> None:
        StageMachine(env.store).start_drafting("scoping", by="the agent")
        raise OperationalError("the connection dropped")  # mid-run, past the stage's own handling

    monkeypatch.setitem(core_jobs._KINDS, api_jobs.SCOPING_RUN, connection_drops)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    jobs.execute(sent[0])
    error = "OperationalError: the connection dropped"
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["error"] == error
    machine = StageMachine(backend.open("demo"))
    assert (machine.status, machine.failure_reason()) == ("failed", error)


def test_a_cut_off_recorded_in_part_fails_its_checkpoint_on_the_next_recovery(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    job_id = _start_and_stop(client, factory, sent, "")
    # recovery wrote job.failed, then stopped before the checkpoint failed and the row ended
    store = backend.open("demo")
    row = m.JobRow.objects.get(job_id=job_id)
    store.append("events", jobs.job_event(JOB_FAILED, job_id, row.name, row.stage, error=CUT_OFF))
    assert StageMachine(store).status == "drafting"
    assert jobs.recover() == []
    machine = StageMachine(backend.open("demo"))
    assert (machine.status, machine.failure_reason()) == ("failed", CUT_OFF)
    assert [kind for kind, _ in _job_events(backend)].count(JOB_FAILED) == 1


def test_a_row_another_process_is_recording_is_left_to_it(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import connections, transaction

    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    job_id = _start_and_stop(client, factory, sent, "")
    holding, release = threading.Event(), threading.Event()

    def other_process() -> None:
        try:
            with transaction.atomic():
                m.JobRow.objects.select_for_update().get(job_id=job_id)
                holding.set()
                assert release.wait(10)
        finally:
            connections.close_all()

    other = threading.Thread(target=other_process)
    other.start()
    assert holding.wait(10)
    try:
        assert jobs.recover() == []  # the row is locked: left to the process that has it
        assert m.JobRow.objects.get(job_id=job_id).state == "running"
    finally:
        release.set()
        other.join()
    assert [kind for kind, _ in _job_events(backend)].count(JOB_FAILED) == 0
    assert jobs.recover() == [f"demo/{job_id}"]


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


def test_queued_jobs_of_copied_data_are_ended_as_cut_off_jobs_are(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #532: restore.sh --fail-queued-jobs ends them through the server, not with SQL on the rows
    import io

    from django.core.management import call_command

    from literate_server import jobs

    sent = _lose_messages(monkeypatch)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    # the job's checkpoint is drafting, as when a run is resumed: it must not stay so
    StageMachine(backend.open("demo")).start_drafting("scoping", by="scoping-agent")
    assert backend.open("demo").meta.stage_status == "drafting"
    out = io.StringIO()
    call_command("failqueuedjobs", stdout=out)
    assert out.getvalue().splitlines() == [
        f"not run: demo/{job_id}",
        "1 queued job(s) ended as failed.",
    ]
    status = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert status["state"] == "failed" and status["error"] == jobs.NOT_RUN
    events = _job_events(backend)
    assert [kind for kind, _ in events] == ["job.queued", "job.failed"]
    assert events[-1][1]["error"] == jobs.NOT_RUN
    assert backend.open("demo").meta.stage_status == "failed"  # not left drafting
    jobs.execute(sent[0])  # a message for it that still arrives runs nothing
    assert [kind for kind, _ in _job_events(backend)] == ["job.queued", "job.failed"]
    assert jobs.fail_queued() == ([], [])  # nothing left queued
    again = client.post("/projects/demo/checkpoints/scoping/run", json={})
    assert again.status_code == 202  # the project accepts a new run
    assert len(jobs.fail_queued()[0]) == 1  # ended, so the test leaves no job behind


def test_a_queued_job_whose_end_cannot_be_recorded_still_cannot_run(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from django.core.management import CommandError, call_command

    from literate_server import jobs

    _lose_messages(monkeypatch)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]

    def broken(*args: Any, **kw: Any) -> None:
        raise RuntimeError("the event log cannot be written")

    monkeypatch.setattr(jobs, "record_cut_off", broken)
    out = io.StringIO()
    call_command("failqueuedjobs", stdout=out)  # the row ended, so the command still succeeds
    assert out.getvalue().splitlines() == [
        f"row ended, its end not recorded (check this project): demo/{job_id}",
        "1 queued job(s) ended as failed.",
    ]
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "failed"
    assert [kind for kind, _ in _job_events(backend)] == ["job.queued"]

    # a job that is still queued afterwards stops the restore: the command exits non-zero
    monkeypatch.undo()
    _lose_messages(monkeypatch)
    client.post("/projects/demo/checkpoints/scoping/run", json={})
    monkeypatch.setattr(jobs, "fail_queued", lambda reason: ([], []))  # nothing could be ended
    monkeypatch.setattr(
        "literate_server.store.management.commands.failqueuedjobs.fail_queued",
        lambda reason: ([], []),
    )
    with pytest.raises(CommandError, match="1 job\\(s\\) are still queued and would run"):
        call_command("failqueuedjobs", stdout=io.StringIO())
    monkeypatch.undo()
    assert len(jobs.fail_queued()[0]) == 1  # ended, so the test leaves no job behind


def test_a_queued_job_whose_end_is_already_written_gets_no_second_event(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs

    _lose_messages(monkeypatch)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    store = backend.open("demo")
    store.append(
        "events", core_jobs.job_event(JOB_FAILED, job_id, "scoping", "scoping", error="no broker")
    )
    StageMachine(backend.open("demo")).start_drafting("scoping", by="scoping-agent")
    assert jobs.fail_queued() == ([f"demo/{job_id}"], [])
    assert [kind for kind, _ in _job_events(backend)] == ["job.queued", "job.failed"]
    status = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert status["state"] == "failed" and status["error"] == "no broker"  # as the log has it
    assert backend.open("demo").meta.stage_status == "failed"  # the checkpoint is not left drafting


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


@job_kind("test.server-args")
def _echo_args(env: JobEnv, args: dict[str, Any]) -> Any:
    return args


def test_a_started_job_runs_its_kind_with_json_args(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The worker gets the arguments as JSON, as from another process (moved from the FastAPI
    app's in-process job manager in H10-6b)."""
    from literate_server.jobs import CeleryJobs

    job_id = CeleryJobs(tmp_path).start(
        backend.open("demo"), "a test job", "test.server-args", {"pair": (1, 2)}, stage="scoping"
    )
    job = _wait(client, job_id)
    assert (job["state"], job["result"], job["error"]) == ("done", {"pair": [1, 2]}, None)


def test_args_that_are_not_json_queue_nothing(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    from literate_server.jobs import CeleryJobs

    store = backend.open("demo")
    with pytest.raises(TypeError):
        CeleryJobs(tmp_path).start(
            store, "bad", "test.server-args", {"x": object()}, stage="scoping"
        )
    assert not [e for e in store.read("events") if e.kind == JOB_QUEUED]
    assert (
        client.put(  # the project is not left busy
            "/projects/demo/checkpoints/scoping/protocol", json={"by": HUMAN, "text": "x"}
        ).status_code
        != 409
    )


# ---- an end that could not be written, and a failure recorded in part (#513) --------------------


def _outage(
    monkeypatch: pytest.MonkeyPatch, whole_database: bool, taken: bool = False
) -> tuple[Any, list[Any]]:
    """The database goes away as a job ends: the end event cannot be written, nor (with
    ``whole_database``) the row; ``taken`` when the job's row was taken before, so every save
    here is the end's. Returns the event to clear when it is back, and the late-end threads
    started."""
    from literate_server import jobs
    from literate_server.store import models as m

    monkeypatch.setattr(jobs, "RETRY_DELAYS", (0,))
    monkeypatch.setattr(jobs, "LATE_RETRY_SECONDS", 0.05)
    away = threading.Event()
    away.set()
    real_ending, real_save, real_later = jobs._ending, m.JobRow.save, jobs._end_later
    started: list[Any] = []
    saves: list[int] = [1] if taken else []

    def ending(*args: Any, **kwargs: Any) -> Any:
        if away.is_set():
            raise ConnectionError("the database is restarting")
        return real_ending(*args, **kwargs)

    def save(self: Any, *args: Any, **kwargs: Any) -> None:
        if saves and away.is_set() and whole_database:  # the first save takes the job
            raise ConnectionError("the database is restarting")
        saves.append(1)
        real_save(self, *args, **kwargs)

    def later(*args: Any, **kwargs: Any) -> Any:
        started.append(real_later(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(jobs, "_ending", ending)
    monkeypatch.setattr(m.JobRow, "save", save)
    monkeypatch.setattr(jobs, "_end_later", later)
    return away, started


@pytest.mark.parametrize("whole_database", [True, False])
def test_an_end_that_could_not_be_written_is_written_once_the_database_is_back(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    whole_database: bool,
) -> None:
    """A project whose job outlived a long outage is freed by the process that ran it, without
    waiting for that process to take another job; and when only the event could not be written
    (the row ended, so the project was free), the log still gets the job's end."""
    from literate_server import jobs

    sent = _lose_messages(monkeypatch)
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    away, started = _outage(monkeypatch, whole_database)
    with pytest.raises(ConnectionError):
        jobs.execute(sent[0], worker="host:1:1")
    state = client.get(f"/projects/demo/jobs/{job_id}").json()["state"]
    assert state == ("running" if whole_database else "done")  # the row alone could still end
    assert [kind for kind, _ in _job_events(backend)] == [JOB_QUEUED, JOB_STARTED]
    away.clear()  # the database is back
    (thread,) = started
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "done"
    assert [kind for kind, _ in _job_events(backend)] == [JOB_QUEUED, JOB_STARTED, JOB_DONE]


def test_a_late_end_event_never_fails_a_checkpoint_that_may_be_at_work_again(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job that lost its database: its row ended, so the project is free and its checkpoint
    may already be drafted by a new run when the event is written late. The late write is the
    event alone."""
    from django.db import OperationalError

    from literate_server import jobs

    sent = _lose_messages(monkeypatch)

    def connection_drops(env: JobEnv, args: dict[str, Any]) -> None:
        StageMachine(env.store).start_drafting("scoping", by="the agent")
        raise OperationalError("the connection dropped")

    monkeypatch.setitem(core_jobs._KINDS, api_jobs.SCOPING_RUN, connection_drops)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    away, started = _outage(monkeypatch, whole_database=False)
    with pytest.raises(ConnectionError):
        jobs.execute(sent[0], worker="host:1:1")
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "failed"  # free again
    assert StageMachine(backend.open("demo")).status == "drafting"  # as a new run would leave it
    away.clear()
    (thread,) = started
    thread.join(timeout=20)
    kinds = [kind for kind, _ in _job_events(backend)]
    assert kinds == [JOB_QUEUED, JOB_STARTED, JOB_FAILED]  # the event is written
    assert StageMachine(backend.open("demo")).status == "drafting"  # and nothing else is touched


def test_a_late_end_stops_when_the_row_was_ended_elsewhere_or_the_tries_run_out(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    monkeypatch.setattr(jobs, "LATE_RETRY_SECONDS", 0.01)
    job_id = _start_and_stop(client, factory, sent, "")  # a row left running
    row = m.JobRow.objects.select_related("project").get(job_id=job_id)
    calls: list[str] = []

    def append() -> None:
        calls.append("append")

    def save() -> None:
        calls.append("save")

    def failing() -> None:
        calls.append("append")
        raise ConnectionError("still away")

    monkeypatch.setattr(jobs, "LATE_RETRIES", 0)
    assert jobs._end_later(row, jobs.RUNNING, append, save) is None  # switched off
    monkeypatch.setattr(jobs, "LATE_RETRIES", 3)
    assert jobs._end_later(row, jobs.RUNNING, None, None) is None  # nothing owed
    thread = jobs._end_later(row, jobs.RUNNING, failing, save)
    assert thread is not None
    thread.join(timeout=20)
    assert calls == ["append"] * 3  # it gave up: the row is left to recovery
    assert jobs.recover() == [f"demo/{job_id}"]  # which ends it as cut off
    calls.clear()
    thread = jobs._end_later(row, jobs.RUNNING, append, save)
    assert thread is not None
    thread.join(timeout=20)
    assert calls == []  # no longer running: nothing is written over what recovery recorded


def test_a_job_that_could_not_be_sent_gets_its_end_late_too(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The broker was unreachable and the database then went away: the row is still ``queued``
    when its end is owed, and is ended as the job's own failure once the database is back."""
    from literate_server import jobs
    from literate_server.store import models as m

    _lose_messages(monkeypatch)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    row = m.JobRow.objects.select_related("project").get(job_id=job_id)
    assert row.state == jobs.QUEUED
    away, started = _outage(monkeypatch, whole_database=True, taken=True)
    with pytest.raises(ConnectionError):
        jobs._end(row, jobs.FAILED, error="the broker cannot be reached")
    assert m.JobRow.objects.get(job_id=job_id).state == jobs.QUEUED  # nothing was written
    away.clear()
    (thread,) = started
    thread.join(timeout=20)
    job = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert (job["state"], job["error"]) == ("failed", "the broker cannot be reached")
    assert [kind for kind, _ in _job_events(backend)] == [JOB_QUEUED, JOB_FAILED]


def test_a_failure_recorded_in_part_fails_its_checkpoint_with_its_own_error(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """job.failed was written for a database error, then the process stopped before the
    checkpoint was failed and the row ended; the error is the job's own, not the cut-off's."""
    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    job_id = _start_and_stop(client, factory, sent, "")
    store = backend.open("demo")
    row = m.JobRow.objects.get(job_id=job_id)
    own = "OperationalError: the connection dropped"
    store.append("events", jobs.job_event(JOB_FAILED, job_id, row.name, row.stage, error=own))
    assert StageMachine(store).status == "drafting"
    assert jobs.recover() == []
    machine = StageMachine(backend.open("demo"))
    assert (machine.status, machine.failure_reason()) == ("failed", own)
    job = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert (job["state"], job["error"]) == ("failed", own)
    assert [kind for kind, _ in _job_events(backend)].count(JOB_FAILED) == 1


# ---- two branches of the late end (#740) ---------------------------------------------------------


def test_a_late_end_fails_the_checkpoint_when_the_row_was_still_owed(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#740 R2-2: the job lost its database and neither its event nor its row could be written,
    so the project stayed busy and no other run can have started. When the database is back the
    late end fails the row and the checkpoint the job left drafting, with the job's own error."""
    from django.db import OperationalError

    from literate_server import jobs

    sent = _lose_messages(monkeypatch)

    def connection_drops(env: JobEnv, args: dict[str, Any]) -> None:
        StageMachine(env.store).start_drafting("scoping", by="the agent")
        raise OperationalError("the connection dropped")

    monkeypatch.setitem(core_jobs._KINDS, api_jobs.SCOPING_RUN, connection_drops)
    job_id = client.post("/projects/demo/checkpoints/scoping/run", json={}).json()["job_id"]
    away, started = _outage(monkeypatch, whole_database=True)
    with pytest.raises(ConnectionError):
        jobs.execute(sent[0], worker="host:1:1")
    assert client.get(f"/projects/demo/jobs/{job_id}").json()["state"] == "running"  # still busy
    assert StageMachine(backend.open("demo")).status == "drafting"
    assert [kind for kind, _ in _job_events(backend)] == [JOB_QUEUED, JOB_STARTED]
    away.clear()  # the database is back
    (thread,) = started
    thread.join(timeout=20)
    assert not thread.is_alive()
    job = client.get(f"/projects/demo/jobs/{job_id}").json()
    assert job["state"] == "failed" and "the connection dropped" in str(job)
    machine = StageMachine(backend.open("demo"))
    assert machine.status == "failed"  # the checkpoint too, not left drafting for ever
    fails = [e for e in machine.history() if e.kind == "stage.fail" and e.stage == "scoping"]
    assert fails and "the connection dropped" in str(fails[-1].data)  # with the job's error
    events = _job_events(backend)
    assert [kind for kind, _ in events] == [JOB_QUEUED, JOB_STARTED, JOB_FAILED]
    assert "the connection dropped" in str(events[-1][1])


def test_a_late_end_waits_while_another_process_holds_the_row(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#740 R2-3: the row is still running but locked by another process (a recovery looking at
    it): the late end writes nothing, looks again, and writes once the lock is released."""
    from django.db import connections, transaction

    from literate_server import jobs
    from literate_server.store import models as m

    sent = _lose_messages(monkeypatch)
    monkeypatch.setattr(jobs, "LATE_RETRY_SECONDS", 0.02)
    monkeypatch.setattr(jobs, "LATE_RETRIES", 500)
    job_id = _start_and_stop(client, factory, sent, "")  # a row left running
    row = m.JobRow.objects.select_related("project").get(job_id=job_id)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:  # another connection takes the row and keeps it
        try:
            with transaction.atomic():
                list(m.JobRow.objects.select_for_update().filter(pk=row.pk))
                held.set()
                release.wait(timeout=30)
        finally:
            connections.close_all()

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(timeout=10)
    calls: list[str] = []
    looks: list[int] = []
    real_filter = m.JobRow.objects.filter

    def counting_filter(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("pk") == row.pk and "state" in kwargs:
            looks.append(1)
        return real_filter(*args, **kwargs)

    monkeypatch.setattr(m.JobRow.objects, "filter", counting_filter)
    try:
        thread = jobs._end_later(
            row, jobs.RUNNING, lambda: calls.append("append"), lambda: calls.append("save")
        )
        assert thread is not None
        time.sleep(0.5)  # some twenty looks, each finding the row held
        assert calls == [] and thread.is_alive()
        # it skipped the locked row and looked again: a blocking wait would be one look, stuck
        assert (looked := len(looks)) >= 3, looked
    finally:
        release.set()
        holder.join(timeout=10)
    thread.join(timeout=20)
    assert not thread.is_alive() and calls == ["append", "save"]  # once, both in one go
