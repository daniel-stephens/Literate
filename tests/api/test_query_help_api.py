"""Query help over the API (#960): drafting and revising as a job, refused outside gather.upload."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.runtime.fake import FakeTurn
from tests.api.test_runs import (  # noqa: F401  (the fixtures)
    Runtimes,
    _always,
    _env,
    _wait,
    client,
    runtimes,
)
from tests.stages.test_query_help import HUMAN, PICKS, _output, _protocol

URL = "/projects/qh/query-help/run"


def test_a_draft_runs_as_a_job_and_leaves_the_checkpoint(
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    tmp_path: Path,
) -> None:
    from literate.core.protocol import protocol_to_yaml

    flow = ProjectFlow.create(tmp_path, "qh", "Query help", "scoping")
    assert client.post(URL, json={"databases": ["scopus"]}).status_code == 409  # at scoping
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    unknown = client.post(URL, json={"databases": ["scopus", "nowhere"]})
    assert unknown.status_code == 422 and "unknown database" in str(unknown.json()["detail"])
    assert client.post(URL, json={"databases": []}).status_code == 422
    assert client.post(URL, json={"databases": ["scopus"], "runtime": "nope"}).status_code == 422
    before = client.get("/projects/qh").json()
    runtimes.script = _always(FakeTurn.final(_output()))
    started = client.post(URL, json={"databases": PICKS, "request": "Keep it broad"})
    assert started.status_code == 202, started.text
    job = _wait(client, "qh", started.json()["job_id"])
    assert job["state"] == "done" and job["result"]["ok"] and job["result"]["version"] == 1
    after = client.get("/projects/qh").json()
    assert (after["checkpoint"], after["status"]) == (before["checkpoint"], before["status"])
    runtimes.script = _always(FakeTurn.failure("the model is down"))
    failed = _wait(client, "qh", client.post(URL, json={"databases": ["scopus"]}).json()["job_id"])
    assert failed["state"] == "done" and not failed["result"]["ok"]
    after = client.get("/projects/qh").json()
    assert (after["checkpoint"], after["status"]) == (before["checkpoint"], before["status"])


def test_read_and_save_the_plan(
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    tmp_path: Path,
) -> None:
    from literate.core.protocol import protocol_to_yaml

    flow = ProjectFlow.create(tmp_path, "qh", "Query help", "scoping")
    first = client.get("/projects/qh/query-help").json()
    assert first["plan"] is None and not first["can_write"]
    assert [d["id"] for d in first["databases"]][:2] == ["scopus", "web_of_science"]
    assert first["databases"][5]["label"] == "Google Scholar"
    assert first["not_run_here"].startswith("No query is run here")
    early = client.put(
        "/projects/qh/query-help",
        json={"by": HUMAN, "base_version": 1, "queries": [{"database": "scopus", "query": "x"}]},
    )
    assert early.status_code == 409 and "gather.upload" in early.json()["detail"]
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    runtimes.script = _always(FakeTurn.final(_output()))
    _wait(client, "qh", client.post(URL, json={"databases": PICKS}).json()["job_id"])
    view = client.get("/projects/qh/query-help").json()
    assert view["can_write"] and view["plan"]["version"] == 1
    plan = view["plan"]["plan"]
    assert plan["databases"] == PICKS and plan["by"] == "query-agent"
    assert all(q["check"] is None for q in plan["queries"])
    url = "/projects/qh/query-help"
    edit = {"by": HUMAN, "base_version": 1, "queries": [{"database": "scopus", "query": "x"}]}
    saved = client.put(url, json=edit)
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 2 and saved.json()["plan"]["by"] == HUMAN
    stale = client.put(url, json=edit)
    assert stale.status_code == 409 and "v2 is the latest" in stale.json()["detail"]
    gone = {"database": "acm", "query": "no"}
    refused = client.put(url, json={**edit, "base_version": 2, "queries": [], "remove": [gone]})
    assert refused.status_code == 422 and "no such query on acm" in refused.json()["detail"]
    # what running the Scopus query gave, recorded by the person (#1047)
    ran = {"database": "scopus", "query": "x", "retrieved": 340, "searched_on": "2027-01-02"}
    recorded = client.put(url, json={"by": HUMAN, "base_version": 2, "results": [ran]})
    assert recorded.status_code == 200, recorded.text
    scopus = next(q for q in recorded.json()["plan"]["queries"] if q["database"] == "scopus")
    assert (scopus["retrieved"], scopus["searched_on"], scopus["recorded_by"]) == (
        340,
        "2027-01-02",
        HUMAN,
    )
    negative = client.put(
        url, json={"by": HUMAN, "base_version": 3, "results": [{**ran, "retrieved": -1}]}
    )
    assert negative.status_code == 422
    assert client.get("/projects/qh").json()["checkpoint"] == "gather.upload"


def test_both_writes_are_refused_while_a_job_runs(
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    backend: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of #972, R1-3: the draft job holds the project; a second draft and a save wait."""
    from literate.core.protocol import protocol_to_yaml

    flow = ProjectFlow.create(tmp_path, "qh", "Query help", "scoping")
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    runtimes.script = _always(FakeTurn.final(_output()))
    _wait(client, "qh", client.post(URL, json={"databases": PICKS}).json()["job_id"])
    holding, release = threading.Event(), threading.Event()
    store_type: Any = backend.store_type
    real = store_type.append

    def slow_done(self: Any, log: Any, record: Any) -> None:
        if getattr(record, "kind", "") == "job.done":
            holding.set()
            assert release.wait(5)
        real(self, log, record)

    monkeypatch.setattr(store_type, "append", slow_done)
    job_id = client.post(URL, json={"databases": PICKS}).json()["job_id"]
    assert holding.wait(5)
    again = client.post(URL, json={"databases": PICKS})
    edit = {"by": HUMAN, "base_version": 2, "queries": [{"database": "scopus", "query": "x"}]}
    save = client.put("/projects/qh/query-help", json=edit)
    release.set()
    assert again.status_code == 409 and "in progress" in again.json()["detail"]
    assert save.status_code == 409 and "in progress" in save.json()["detail"]
    _wait(client, "qh", job_id)


def test_the_view_says_why_the_latest_draft_failed_until_a_new_one_starts(
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    tmp_path: Path,
) -> None:
    """#1003: a draft that failed while the page was closed still says why when it is opened."""
    from literate.core.protocol import protocol_to_yaml

    flow = ProjectFlow.create(tmp_path, "qh", "Query help", "scoping")
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(_protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    view = "/projects/qh/query-help"
    assert client.get(view).json()["last_failure"] is None  # no draft ran
    runtimes.script = _always(FakeTurn.failure("the model is down"))
    _wait(client, "qh", client.post(URL, json={"databases": ["scopus"]}).json()["job_id"])
    # read afresh, as a page opened after the job ended does
    assert "the model is down" in client.get(view).json()["last_failure"]
    runtimes.script = _always(FakeTurn.final(_output()))
    _wait(client, "qh", client.post(URL, json={"databases": PICKS}).json()["job_id"])
    after = client.get(view).json()
    assert after["last_failure"] is None and after["plan"]["version"] == 1


def test_last_failure_reads_the_event_log() -> None:
    """A draft job failing outright counts; a new draft starting clears it; other jobs and a
    person's saved edits do not change it (#1003)."""
    from literate.api.query_help import DRAFT_JOB, last_failure
    from literate.core.jobs import JOB_FAILED, JOB_STARTED, job_event
    from literate.core.models import Event
    from literate.stages.query_help import DRAFTED, EDITED, FAILED

    def ev(kind: str, **data: object) -> Event:
        return Event(kind=kind, stage="gather.upload", by="x", data=dict(data))

    started = job_event(JOB_STARTED, "job-1", DRAFT_JOB, "gather.upload")
    cut_off = job_event(JOB_FAILED, "job-1", DRAFT_JOB, "gather.upload", error="the worker stopped")
    other = job_event(JOB_FAILED, "job-2", "draft the plan", "synthesis", error="other")
    failed = ev(FAILED, reason="max_turns: no answer")
    assert last_failure([]) is None
    assert last_failure([started, cut_off]) == "the worker stopped"
    assert last_failure([started, failed, other, ev(EDITED, version=2)]) == "max_turns: no answer"
    assert last_failure([started, failed, started]) is None  # a new draft is under way
    assert last_failure([failed, ev(DRAFTED, version=3)]) is None
    # the worker stopped after the run had ended: the run's own result stands (#1012 R1-2)
    assert last_failure([started, ev(DRAFTED, version=3), cut_off]) is None
    assert last_failure([started, failed, cut_off]) == "max_turns: no answer"
