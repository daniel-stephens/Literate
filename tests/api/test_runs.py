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


def test_gather_search_plan_then_the_approved_queries(
    client: TestClient, runtimes: Runtimes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_search import SEEDS, Provider, _output, _to_gather_search

    flow = ProjectFlow.create(tmp_path, "search", "Search", "scoping")
    _to_gather_search(flow, SEEDS)
    monkeypatch.setattr("literate.core.review_config.connector_for", lambda name: Provider()(name))
    view = {"kind": "synonyms", "name": "Context window", "why": "Not in the queries."}
    runtimes.script = _always(FakeTurn.final(_output(perspectives=[view])))
    job = _run(client, "search", "gather.search")
    assert job["state"] == "done" and job["result"]["ok"] and job["result"]["plan_version"] == 1
    plan = client.get("/projects/search/checkpoints/gather.search").json()["plan"]
    assert plan["perspectives"] == [{**view, "terms": []}]  # H13-1a: sent with the plan
    assert [q["database"] for q in plan["queries"]] == ["openalex", "arxiv"]
    assert plan["concepts"] and plan["queries"][0]["query"]
    approved = client.post(
        "/projects/search/checkpoints/gather.search/approve-queries", json={"by": HUMAN}
    )
    assert approved.status_code == 200 and approved.json()["approved_plan"] == 1
    refused = client.post(
        "/projects/search/checkpoints/gather.search/run", json={"request": "more"}
    )
    assert refused.status_code == 422 and "without a model" in refused.json()["detail"]
    asked = len(runtimes.asked)
    job = _run(client, "search", "gather.search")
    assert job["state"] == "done" and job["result"]["plan_version"] == 1
    assert [r["database"] for r in job["result"]["runs"]] == ["openalex", "arxiv"]
    assert len(runtimes.asked) == asked  # the approved queries need no runtime
    assert client.get("/projects/search").json()["status"] == "awaiting_review"


def test_the_person_edits_the_queries(
    client: TestClient, runtimes: Runtimes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_search import SEEDS, Provider, _output, _to_gather_search

    flow = ProjectFlow.create(tmp_path, "edit", "Edit", "scoping")
    _to_gather_search(flow, SEEDS)
    monkeypatch.setattr("literate.core.review_config.connector_for", lambda name: Provider()(name))
    runtimes.script = _always(FakeTurn.final(_output()))
    url = "/projects/edit/checkpoints/gather.search/plan"
    early = client.put(url, json={"by": HUMAN, "queries": [{"database": "arxiv", "query": "x"}]})
    assert early.status_code == 409 and "awaits review" in early.json()["detail"]  # no job
    assert not [e for e in flow.store.read("events") if e.kind.startswith("job.")]
    _run(client, "edit", "gather.search")
    for body, status, message in (
        ({"by": "agent", "queries": [{"database": "arxiv", "query": "x"}]}, 422, "human id"),
        ({"by": HUMAN, "queries": [{"database": "arxiv", "query": " "}]}, 422, "is empty"),
        ({"by": HUMAN, "queries": [{"database": "nowhere", "query": "x"}]}, 422, "unknown"),
        (
            {"by": HUMAN, "queries": [{"database": "arxiv", "query": "a"}] * 2},
            422,
            "one query per database",
        ),
    ):
        sender = client if body["by"] == HUMAN else client.as_user(str(body["by"]), "edit")
        refused = sender.put(url, json=body)
        assert refused.status_code == status and message in refused.json()["detail"], body
    response = client.put(
        url, json={"by": HUMAN, "queries": [{"database": "arxiv", "query": "ti:benchmark"}]}
    )
    assert response.status_code == 202, response.text
    job = _wait(client, "edit", response.json()["job_id"])
    assert job["state"] == "done" and job["result"] == {"plan_version": 2}
    view = client.get("/projects/edit/checkpoints/gather.search").json()
    arxiv = next(q for q in view["plan"]["queries"] if q["database"] == "arxiv")
    assert arxiv["query"] == "ti:benchmark" and arxiv["check"]["status"] == "ok"
    assert client.get("/projects/edit").json()["status"] == "awaiting_review"

    # H13-1b: add a query beside a database's own, replace a named one, remove one, edit keywords
    def edit(body: dict[str, Any]) -> Any:
        sent = client.put(url, json={"by": HUMAN, **body})
        assert sent.status_code == 202, sent.text
        assert _wait(client, "edit", sent.json()["job_id"])["state"] == "done"
        return client.get("/projects/edit/checkpoints/gather.search").json()["plan"]

    plan = edit({"queries": [{"database": "arxiv", "query": "abs:context", "add": True}]})
    assert [q["query"] for q in plan["queries"] if q["database"] == "arxiv"] == [
        "ti:benchmark",
        "abs:context",
    ]
    for body, message in (
        ({"queries": [{"database": "arxiv", "query": "x"}]}, "arxiv has 2 queries"),
        (
            {"queries": [{"database": "arxiv", "query": "x", "was": "abs:context", "add": True}]},
            "either added or replaces",
        ),
        ({"remove": [{"database": "arxiv", "query": "never there"}]}, "no such query"),
        ({"concepts": [{"name": "LLM", "terms": []}]}, "concepts:"),
        ({}, "no queries to change"),
        # an overlong query is a refusal (422), not a server error
        ({"queries": [{"database": "arxiv", "query": "x" * 1001, "add": True}]}, "at most 1000"),
    ):
        refused = client.put(url, json={"by": HUMAN, **body})
        assert refused.status_code == 422 and message in refused.json()["detail"], body
    plan = edit(
        {
            "queries": [{"database": "arxiv", "query": "abs:window", "was": "abs:context"}],
            "remove": [{"database": "arxiv", "query": "ti:benchmark"}],
            "concepts": [{"name": "LLM", "terms": ["LLM", "foundation model"]}],
        }
    )
    assert [q["query"] for q in plan["queries"] if q["database"] == "arxiv"] == ["abs:window"]
    assert plan["concepts"] == [{"name": "LLM", "terms": ["LLM", "foundation model"]}]
    assert client.get("/projects/edit").json()["status"] == "awaiting_review"


def test_the_gap_analysis_over_the_api(
    client: TestClient, runtimes: Runtimes, tmp_path: Path
) -> None:
    # H13-2a: run it as a job, read it with the person's decisions, decide a gap
    from tests.stages.test_gaps import PAPERS
    from tests.stages.test_gaps import _output as gaps
    from tests.stages.test_search import _to_gather_search

    flow = ProjectFlow.create(tmp_path, "gaps", "Gaps", "scoping")
    assert client.post("/projects/gaps/gaps/run", json={}).status_code == 409  # no protocol yet
    _to_gather_search(flow, PAPERS)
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
    assert client.get("/projects/gaps").json()["checkpoint"] == "gather.search"  # nothing moved
    # a damaged analysis file is told apart from "never run"
    flow.store.write_version("gap_analysis", "gaps: [")
    damaged = client.get("/projects/gaps/gaps").json()
    assert damaged["analysis"] is None and "invalid gap analysis" in damaged["error"]


def test_gather_snowball(
    client: TestClient, runtimes: Runtimes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_snowball import GO, _selection, _to_snowball, provider

    flow = ProjectFlow.create(tmp_path, "snow", "Snow", "scoping")
    _to_snowball(flow)
    monkeypatch.setattr("literate.core.review_config.connector_for", provider)
    runtimes.script = _always(FakeTurn.final(_selection(GO)))
    job = _run(client, "snow", "gather.snowball")
    assert job["state"] == "done" and job["result"]["selected"] == 1
    draft = client.get("/projects/snow/checkpoints/gather.snowball").json()["draft"]
    assert len(draft["selected"]) == 1 and draft["candidates"]
    chosen = draft["selected"][0]["id"]
    assert chosen in {c["id"] for c in draft["candidates"]}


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
    ]
    for checkpoint, body, status, message in cases:
        response = client.post(f"/projects/ref/checkpoints/{checkpoint}/run", json=body)
        assert response.status_code == status, (checkpoint, response.text)
        assert message in response.text, checkpoint
    assert len(ProjectFlow.open(tmp_path, "ref").store.read("events")) == events
    missing = client.post(
        "/projects/ref/checkpoints/gather.search/approve-queries", json={"by": HUMAN}
    )
    assert missing.status_code == 409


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


def test_a_database_turned_off_for_the_review_is_skipped(
    client: TestClient, runtimes: Runtimes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_search import SEEDS, Provider, _output, _to_gather_search

    flow = ProjectFlow.create(tmp_path, "search", "Search", "scoping")
    _to_gather_search(flow, SEEDS)
    monkeypatch.setattr("literate.core.review_config.connector_for", lambda name: Provider()(name))
    runtimes.script = _always(FakeTurn.final(_output()))
    _run(client, "search", "gather.search")
    client.post("/projects/search/checkpoints/gather.search/approve-queries", json={"by": HUMAN})
    turned = client.put("/projects/search/config", json={"by": HUMAN, "databases": ["openalex"]})
    assert turned.status_code == 200
    job = _run(client, "search", "gather.search")
    runs = {r["database"]: r for r in job["result"]["runs"]}
    assert runs["openalex"]["status"] == "ok"
    assert runs["arxiv"]["status"] == "skipped"
    assert runs["arxiv"]["reason"] == "turned off for this review"
    stored = [flow.store.read_search_run(r) for r in flow.store.list_search_runs()]
    assert any(r.database == "arxiv" and r.status == "skipped" for r in stored)


def test_snowball_lookups_skip_a_turned_off_database(
    client: TestClient, runtimes: Runtimes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_snowball import _to_snowball, provider

    flow = ProjectFlow.create(tmp_path, "snow", "Snow", "scoping")
    _to_snowball(flow)
    monkeypatch.setattr("literate.core.review_config.connector_for", provider)
    client.put("/projects/snow/config", json={"by": HUMAN, "databases": ["arxiv"]})
    job = _run(client, "snow", "gather.snowball")
    assert job["state"] == "done" and job["result"]["stop_reason"] == "no_lookups"
    stored = [flow.store.read_search_run(r) for r in flow.store.list_search_runs()]
    lookups = [r for r in stored if r.database in ("openalex", "semantic_scholar")]
    assert lookups and all(r.status == "skipped" for r in lookups)
    assert {r.reason for r in lookups} == {"turned off for this review"}
