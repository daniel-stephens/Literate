"""Running every later checkpoint through the API, and approving queries (issue H5-1b)."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend

HUMAN = "dana"
Script = Callable[[list[Any]], FakeTurn | None]


class Runtimes:
    """Builds a fake runtime that answers with ``script``; records the names asked for."""

    def __init__(self) -> None:
        self.script: Script = lambda messages: None
        self.asked: list[str] = []

    def __call__(self, name: str, tracker: CostTracker) -> Any:
        self.asked.append(name)
        if name == "nope":
            raise ValueError("unknown runtime 'nope'")
        return FakeRuntime(self.script, tracker)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")


@pytest.fixture
def runtimes() -> Runtimes:
    return Runtimes()


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, runtimes: Runtimes) -> TestClient:
    client = backend.client(runtimes, raise_server_exceptions=False)
    return client


def _always(turn: FakeTurn) -> Script:
    return lambda messages: turn


def _wait(client: TestClient, slug: str, job_id: str) -> dict[str, Any]:
    for _ in range(1000):
        state = client.get(f"/projects/{slug}/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def _run(client: TestClient, slug: str, checkpoint: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/projects/{slug}/checkpoints/{checkpoint}/run", json=body)
    assert response.status_code == 202, response.text
    job = _wait(client, slug, response.json()["job_id"])
    events = client.backend.open(slug).read("events")  # type: ignore[attr-defined]
    jobs = [
        e for e in events if e.kind.startswith("job.") and e.data.get("name") == f"run {checkpoint}"
    ]
    assert {"job.queued", "job.done"} <= {e.kind for e in jobs}, checkpoint
    return job


def test_the_gap_analysis_over_the_api(
    client: TestClient, runtimes: Runtimes, tmp_path: Path
) -> None:
    # H13-2a: run it as a job, read it with the person's decisions, decide a gap
    from tests.stages.gather_helpers import to_filter
    from tests.stages.test_gaps import PAPERS
    from tests.stages.test_gaps import _output as gaps

    flow = ProjectFlow.create(tmp_path, "gaps", "Gaps", "scoping")
    assert client.post("/projects/gaps/gaps/run", json={}).status_code == 409  # no protocol yet
    to_filter(flow, PAPERS)
    assert client.get("/projects/gaps/gaps").json() == {"analysis": None}
    asked = client.post("/projects/gaps/gaps/run", json={"request": "look at methods"})
    assert asked.status_code == 422 and "without the person's view" in asked.json()["detail"]
    runtimes.script = _always(FakeTurn.final(gaps()))
    started = client.post("/projects/gaps/gaps/run", json={})
    assert started.status_code == 202, started.text
    job = _wait(client, "gaps", started.json()["job_id"])
    assert job["state"] == "done" and job["result"]["ok"] and job["result"]["gaps"] == 2
    view = client.get("/projects/gaps/gaps").json()
    assert view["library_now"] == 2 and view["analysis"]["library_size"] == 2
    assert [(g["id"], g["kind"], g["decision"]) for g in view["analysis"]["gaps"]] == [
        ("G1", "period", None),
        ("G2", "population", None),
    ]
    url = "/projects/gaps/gaps/decide"
    body = {"by": HUMAN, "version": 1, "gap": "G1", "decision": "accepted", "note": "Agreed."}
    decided = client.post(url, json=body)
    assert decided.status_code == 200 and decided.json()["decision"] == "accepted"
    assert client.post(url, json={**body, "gap": "G9"}).status_code == 422
    assert client.post(url, json={**body, "decision": "maybe"}).status_code == 422
    assert client.post(url, json={**body, "version": 3}).status_code == 409
    first = client.get("/projects/gaps/gaps").json()["analysis"]["gaps"][0]
    assert first["decision"] == {
        "gap": "G1",
        "decision": "accepted",
        "by": HUMAN,
        "note": "Agreed.",
    }
    assert client.get("/projects/gaps").json()["checkpoint"] == "filter"  # nothing moved
    # a damaged analysis file is told apart from "never run"
    flow.store.write_version("gap_analysis", "gaps: [")
    damaged = client.get("/projects/gaps/gaps").json()
    assert damaged["analysis"] is None and "invalid gap analysis" in damaged["error"]


def test_filter_with_max_papers(client: TestClient, runtimes: Runtimes, tmp_path: Path) -> None:
    from tests.stages.test_filter import _output, _to_filter, label_sample

    flow = ProjectFlow.create(tmp_path, "filt", "Filter", "scoping")
    _to_filter(flow, start=False)
    label_sample(flow)
    runtimes.script = _always(FakeTurn.final(_output()))
    job = _run(client, "filt", "filter", max_papers=1)
    assert job["result"]["stop_reason"] == "unscreened" and job["result"]["screened"] == 1
    job = _run(client, "filt", "filter")
    assert job["result"]["ok"] and job["result"]["counts"]["include"] == 2
    jobs = [e for e in flow.store.read("events") if e.kind.startswith("job.")]
    assert jobs and {e.stage for e in jobs} == {"filter"}  # the run's own stage, not scoping
    ids = [e.data["job_id"] for e in jobs if e.kind == "job.queued"]
    assert len(ids) == len(set(ids)) == 2


def test_review_and_synthesis(client: TestClient, runtimes: Runtimes, tmp_path: Path) -> None:
    from tests.core.test_synthesis import _output as synthesis_output
    from tests.stages.test_review import _output, _to_review, verify_all

    flow = ProjectFlow.create(tmp_path, "rev", "Review", "scoping")
    _to_review(flow, start=False, blank=False)
    runtimes.script = _always(FakeTurn.final(_output()))
    job = _run(client, "rev", "review")
    assert job["result"]["ok"] and job["result"]["answered"] == 2
    verify_all(ProjectFlow.open(tmp_path, "rev"))
    assert client.post("/projects/rev/checkpoints/review/approve", json={"by": HUMAN}).is_success
    runtimes.script = _always(FakeTurn.final(synthesis_output()))
    job = _run(client, "rev", "synthesis")
    assert job["result"]["ok"] and job["result"]["report_version"] == 1
    view = client.get("/projects/rev/checkpoints/synthesis").json()
    assert view["document"] == "report"
    cited = view["citations"]  # every key the report uses, linked to its paper (H5-14)
    assert cited and all(c["key"] in view["text"] for c in cited)
    library = ProjectFlow.open(tmp_path, "rev").store.list_papers()
    assert {c["paper_id"] for c in cited} <= set(library)


def test_refusals_write_nothing(client: TestClient, runtimes: Runtimes, tmp_path: Path) -> None:
    from tests.stages.test_filter import _to_filter

    flow = ProjectFlow.create(tmp_path, "ref", "Refusals", "scoping")
    _to_filter(flow, start=False)
    events = len(flow.store.read("events"))
    cases = [
        ("scoping", {}, 409, "cannot run scoping"),  # its own route answers first
        ("gather.upload", {}, 422, "no agent"),
        ("project", {}, 422, "no agent"),
        ("done", {}, 422, "unknown checkpoint"),
        ("review", {}, 409, "the project is at filter"),
        ("synthesis", {"max_papers": 2}, 422, "filter and review only"),
        ("filter", {"runtime": "nope"}, 422, "unknown runtime"),
        ("filter", {"max_papers": 0}, 422, ""),
        # taken out in #973: refused with the reason, wherever the project is
        ("gather.search", {}, 409, "cannot run gather.search: the person searches the databases"),
        (
            "gather.snowball",
            {},
            409,
            "cannot run gather.snowball: the person searches the databases",
        ),
    ]
    for checkpoint, body, status, message in cases:
        response = client.post(f"/projects/ref/checkpoints/{checkpoint}/run", json=body)
        assert response.status_code == status, (checkpoint, response.text)
        assert message in response.text, checkpoint
    assert len(ProjectFlow.open(tmp_path, "ref").store.read("events")) == events
    gone = client.post(  # the route went with the query agent (#973)
        "/projects/ref/checkpoints/gather.search/approve-queries", json={"by": HUMAN}
    )
    assert gone.status_code in (404, 405)


def test_nothing_else_while_a_run_holds_the_project(
    client: TestClient, runtimes: Runtimes, tmp_path: Path
) -> None:
    import threading

    from tests.stages.test_filter import _output, _to_filter, label_sample

    flow = ProjectFlow.create(tmp_path, "busy", "Busy", "scoping")
    _to_filter(flow, start=False)
    label_sample(flow)
    started, release = threading.Event(), threading.Event()

    def blocking(messages: list[Any]) -> FakeTurn:
        started.set()
        assert release.wait(5)
        return FakeTurn.final(_output())

    runtimes.script = blocking
    job_id = client.post("/projects/busy/checkpoints/filter/run", json={}).json()["job_id"]
    assert started.wait(5)
    try:  # on Django the test may stop at an unported route: the job must still end
        for path, body in (
            ("/projects/busy/checkpoints/filter/run", {}),
            ("/projects/busy/checkpoints/filter/approve", {"by": HUMAN}),
            ("/projects/busy/chat", {"text": "hi"}),
        ):
            response = client.post(path, json=body)
            assert response.status_code == 409 and "in progress" in response.json()["detail"], path
    finally:
        release.set()
    assert _wait(client, "busy", job_id)["state"] == "done"


def test_a_draft_awaiting_review_or_approved_is_not_redrafted(
    client: TestClient, runtimes: Runtimes, tmp_path: Path
) -> None:
    from tests.stages.test_filter import _output, _to_filter, label_sample

    flow = ProjectFlow.create(tmp_path, "done", "Done", "scoping")
    _to_filter(flow, start=False)
    label_sample(flow)
    runtimes.script = _always(FakeTurn.final(_output()))
    assert _run(client, "done", "filter")["result"]["ok"]
    events = len(ProjectFlow.open(tmp_path, "done").store.read("events"))
    again = client.post("/projects/done/checkpoints/filter/run", json={})
    assert again.status_code == 409 and "awaiting_review" in again.json()["detail"]
    assert len(ProjectFlow.open(tmp_path, "done").store.read("events")) == events
    ProjectFlow.open(tmp_path, "done").approve("filter", by=HUMAN)
    events = len(ProjectFlow.open(tmp_path, "done").store.read("events"))
    after = client.post("/projects/done/checkpoints/filter/run", json={})
    assert after.status_code == 409 and "the project is at review" in after.json()["detail"]
    assert len(ProjectFlow.open(tmp_path, "done").store.read("events")) == events
