"""The learning rounds over the API (H3-5b, #361)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_run import Factory, client, factory  # noqa: F401  (fixtures)
from tests.stages.test_filter import HUMAN, PAPERS, _output, _to_filter
from tests.stages.test_learning import MORE, _seeded


def _at_filter(tmp_path: Path, label: bool = True) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "r", "Rounds", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    if label:
        flow.decide([(p, "include", "I1", "fits") for p in _seeded(flow)[:5]], by=HUMAN)
    return flow


def _wait(api: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(1000):
        state = api.get(f"/projects/r/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_a_round_starts_as_a_job_and_the_view_follows(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    _at_filter(tmp_path)
    before = client.get("/projects/r/screening/rounds").json()
    assert before["can_start"] is True and before["rounds"] == []
    factory.scripts.append([FakeTurn.final(_output(i1="unclear", confidence=0.4))])
    started = client.post("/projects/r/screening/rounds", json={})
    assert started.status_code == 202, started.text
    done = _wait(client, started.json()["job_id"])
    assert done["state"] == "done" and done["result"]["round"] == 2, done
    view = client.get("/projects/r/screening/rounds").json()
    assert view["rounds"][0]["round"] == 2 and len(view["rounds"][0]["picked"]) == 5
    assert "pool" not in view["rounds"][0]
    assert view["can_start"] is False and "label the 5 chosen papers first" in view["why_not"]


def test_a_round_is_refused_before_the_labels(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    _at_filter(tmp_path, label=False)
    refused = client.post("/projects/r/screening/rounds", json={})
    assert (
        refused.status_code == 409 and "label the 5 chosen papers first" in refused.json()["detail"]
    )
    assert client.post("/projects/r/screening/rounds", json={"request": "x"}).status_code == 422
    assert client.post("/projects/r/screening/rounds", json={"max_papers": 3}).status_code == 422
    store = backend.open("r")
    assert not [e for e in store.read("events") if e.kind in ("learning.round", "agent.run")]


def test_a_round_that_stops_reports_it_in_the_job(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    _at_filter(tmp_path)
    factory.scripts.append([FakeTurn.failure("connection reset")])
    done = _wait(client, client.post("/projects/r/screening/rounds", json={}).json()["job_id"])
    assert done["state"] == "done" and done["result"]["ok"] is False
    assert done["result"]["stopped"] == "error" and "connection reset" in done["result"]["reason"]
    assert client.get("/projects/r/screening/rounds").json()["rounds"] == []


@pytest.mark.blind_check
def test_a_filter_run_over_the_api_waits_for_the_blind_check(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    flow = _at_filter(tmp_path, label=False)
    flow.decide([(p, "include", "I1", "fits") for p in _seeded(flow)[:20]], by=HUMAN)
    factory.scripts.append([FakeTurn.final(_output())])
    started = client.post("/projects/r/checkpoints/filter/run", json={})
    assert started.status_code == 202, started.text
    done = _wait(client, started.json()["job_id"])
    assert done["result"]["stop_reason"] == "needs_labels"
    assert "blind check papers" in done["result"]["reason"]
    draft = client.get("/projects/r/checkpoints/filter").json()
    assert draft["check"]["status"] == "pending" and len(draft["check"]["papers"]) == 10


@pytest.mark.blind_check
def test_going_ahead_after_a_failed_check_over_the_api(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    from literate.stages.filter import run_filter
    from tests.stages.test_holdout import _agent, _check_papers, _label_as_agent

    flow = _at_filter(tmp_path, label=False)
    _label_as_agent(flow, _seeded(flow)[:20])
    refused = client.post("/projects/r/screening/check/accept", json={"by": HUMAN, "reason": "x"})
    assert refused.status_code == 409
    _label_as_agent(flow, _check_papers(flow), agree=False)
    run_filter(flow, *_agent(flow))
    blank = client.post("/projects/r/screening/check/accept", json={"by": HUMAN, "reason": "  "})
    assert blank.status_code == 422
    agent = client.as_user("filter-agent", "r").post(
        "/projects/r/screening/check/accept", json={"by": "filter-agent", "reason": "fine"}
    )
    assert agent.status_code == 403  # an account named like an agent (literate_server.actor)
    store = backend.open("r")
    assert not [e for e in store.read("events") if e.kind == "holdout.accepted"]
    ok = client.post(
        "/projects/r/screening/check/accept", json={"by": HUMAN, "reason": "borderline papers"}
    )
    assert ok.status_code == 200 and ok.json()["accepted"] == "borderline papers"
    draft = client.get("/projects/r/checkpoints/filter").json()
    assert draft["check"]["status"] == "accepted"
