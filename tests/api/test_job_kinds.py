"""Every job the API starts is a kind with JSON arguments, run through the registry (H10-5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from literate.api import jobs
from literate.api.context import Projects
from literate.api.jobs import CUT_OFF, record_cut_off
from literate.core.flow import ProjectFlow
from literate.core.jobs import (
    JOB_ACTOR,
    JOB_DONE,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_STARTED,
    JobEnv,
    job_kind,
    job_kinds,
)
from literate.core.machine import StageMachine
from literate.core.store import ProjectStore
from literate.ingest.upload import INGEST
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_run import OUTPUT, Factory, _wait, client, factory  # noqa: F401

API = Path(jobs.__file__).parent
KINDS = {
    jobs.SCOPING_RUN,
    jobs.SCOPING_EXPLORE,
    jobs.CRITERIA_TRIAL,
    jobs.CHECKPOINT_RUN,
    jobs.SEARCHES_RUN,
    jobs.QUERIES_EDIT,
    jobs.GUIDE_DRAFT,
    jobs.RESCREEN,
    jobs.LEARNING_ROUND,
    jobs.FULLTEXT_RUN,
    jobs.APPRAISAL_RUN,
    jobs.PLAN_RUN,
    jobs.CERTAINTY_RUN,
    INGEST,
}


def test_every_kind_is_registered() -> None:
    assert set(job_kinds()) >= KINDS


def test_routes_start_jobs_only_through_the_registry() -> None:
    """No route queues a callable of its own: each names a kind (``start_job``); the upload's
    ingest jobs name theirs too (``literate.ingest.upload``)."""
    for path in API.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name != "context.py":
            for call in ("JobRunner(", ".runner(", ".claim("):
                assert call not in text, (path.name, call)


def test_a_started_job_runs_its_kind_with_json_args(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    @job_kind("test.api-kind")
    def kind(env: JobEnv, args: dict[str, Any]) -> str:
        seen.append(args)
        return env.store.slug

    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    projects = Projects()
    job_id = projects.start(
        store, "a test job", "test.api-kind", {"pair": (1, 2)}, stage="scoping", runtime_for=None
    )
    projects.close()
    assert seen == [{"pair": [1, 2]}]  # as a worker in another process would receive them
    assert projects.status("demo", job_id) == {
        "job_id": job_id,
        "state": "done",
        "result": "demo",
        "error": None,
    }
    events = [(e.kind, e.stage, e.data) for e in store.read("events") if e.kind.startswith("job.")]
    assert events == [
        (kind_, "scoping", {"job_id": job_id, "name": "a test job"})
        for kind_ in (JOB_QUEUED, JOB_STARTED, JOB_DONE)
    ]


def test_args_that_are_not_json_queue_nothing(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    projects = Projects()
    with pytest.raises(TypeError):
        projects.start(
            store, "bad", jobs.SEARCHES_RUN, {"x": object()}, stage="scoping", runtime_for=None
        )
    assert not projects.is_busy("demo")
    assert not [e for e in store.read("events") if e.kind == JOB_QUEUED]


def test_a_jobs_events_and_status_are_the_same_on_both_servers(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
) -> None:
    """Parity (H10-5): the FastAPI app runs the job in its process, Django in the Celery worker."""
    factory.scripts.append([FakeTurn.final(OUTPUT)])
    started = client.post("/projects/demo/checkpoints/scoping/run", json={"request": "x"})
    assert started.status_code == 202 and started.json() == {"job_id": "job-0001"}
    job = _wait(client, "job-0001")
    assert (job["state"], job["error"], job["result"]["protocol_version"]) == ("done", None, 1)
    events = [
        (e.kind, e.stage, e.by, e.data)
        for e in backend.open("demo").read("events")
        if e.kind.startswith("job.")
    ]
    data = {"job_id": "job-0001", "name": "run scoping"}
    assert events == [
        (kind, "scoping", JOB_ACTOR, data) for kind in (JOB_QUEUED, JOB_STARTED, JOB_DONE)
    ]
    assert client.get("/projects/demo/jobs/job-0002").status_code == 404


def test_a_cut_off_job_fails_only_the_checkpoint_it_drafts(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    flow.approve("project", by="dana")
    flow.machine.start_drafting("scoping", by="dana")
    record_cut_off(flow.store, jobs.SCOPING_EXPLORE, "job-0001", "explore scoping", "scoping")
    assert StageMachine(flow.store).status == "drafting"  # exploring does not draft
    record_cut_off(flow.store, jobs.SCOPING_RUN, "job-0002", "run scoping", "scoping")
    machine = StageMachine(flow.store)
    assert (machine.status, machine.failure_reason()) == ("failed", CUT_OFF)
    failed = [e.data for e in flow.store.read("events") if e.kind == JOB_FAILED]
    assert failed == [
        {"job_id": "job-0001", "name": "explore scoping", "error": CUT_OFF},
        {"job_id": "job-0002", "name": "run scoping", "error": CUT_OFF},
    ]


def test_an_unknown_kind_queues_nothing(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    projects = Projects()
    with pytest.raises(KeyError, match="no job kind"):
        projects.start(store, "bad", "no.such-kind", {}, stage="scoping", runtime_for=None)
    assert not projects.is_busy("demo")
    assert not [e for e in store.read("events") if e.kind == JOB_QUEUED]
