"""Every job the API starts is a kind with JSON arguments, run through the registry (H10-5)."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from literate.api import jobs
from literate.api.jobs import CUT_OFF, record_cut_off
from literate.core.flow import ProjectFlow
from literate.core.jobs import (
    JOB_ACTOR,
    JOB_DONE,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_STARTED,
    job_kinds,
)
from literate.core.machine import StageMachine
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


def test_a_jobs_events_and_status(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
) -> None:
    """A route's job runs in the Celery worker and records its events and status (H10-5)."""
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
