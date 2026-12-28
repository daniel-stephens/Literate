"""Query help over the API (#960): drafting and revising as a job, refused outside gather.upload."""

from __future__ import annotations

from pathlib import Path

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
    assert unknown.status_code == 422 and "unknown database" in unknown.json()["detail"]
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
