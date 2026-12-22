"""Drafting the screening guide over the API (H3-4b, #355)."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_run import Factory, client, factory  # noqa: F401  (fixtures)
from tests.stages.test_filter import HUMAN, _to_filter
from tests.stages.test_guide_agent import RULE


def _at_filter(tmp_path: Path, decide: bool = True) -> None:
    flow = ProjectFlow.create(tmp_path, "g", "Guide", "scoping")
    _to_filter(flow, start=False)
    if decide:
        flow.decide([("p-abs", "include", "I1", "an LLM benchmark")], by=HUMAN)


def test_a_draft_runs_as_a_job_and_is_listed_not_adopted(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    _at_filter(tmp_path)
    factory.scripts.append([FakeTurn.final({"rules": [RULE]})])
    started = client.post("/projects/g/screening/guide/draft", json={})
    assert started.status_code == 202, started.text
    done = _wait_g(client, started.json()["job_id"])
    assert done["state"] == "done" and done["result"]["guide_version"] == 1, done
    guide = client.get("/projects/g/screening/guide").json()
    assert guide == {"adopted": None, "versions": [1]}
    assert client.get("/projects/g/screening/guide/1").json()["by"] == "guide-agent"


def test_a_draft_is_refused_before_any_decision(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    _at_filter(tmp_path, decide=False)
    refused = client.post("/projects/g/screening/guide/draft", json={})
    assert refused.status_code == 409 and "decide some papers first" in refused.json()["detail"]
    assert backend.open("g").list_versions("guide") == []


def _wait_g(api: TestClient, job_id: str) -> dict:  # type: ignore[type-arg]
    import time

    for _ in range(500):
        state = api.get(f"/projects/g/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")
