"""Overturns and re-screening over the API (H3-7a, #371)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from literate.core.calibration import calibration_sample
from literate.core.flow import ProjectFlow
from literate.core.guide import write_guide
from literate.runtime.fake import FakeTurn
from literate.stages.filter import run_filter
from tests.api.test_run import Factory, client, factory  # noqa: F401  (fixtures)
from tests.stages.test_filter import HUMAN, PAPERS, _output, _to_filter
from tests.stages.test_learning import MORE
from tests.stages.test_overturns import _agent


def _screened(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "o", "Overturns", "scoping")
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    flow.decide([(p, "include", "I1", "fits") for p in calibration_sample(flow.store)], by=HUMAN)
    assert run_filter(flow, *_agent(flow)).ok
    return flow


def _wait(api: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(1000):
        state = api.get(f"/projects/o/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_overturns_and_a_rescreen_over_the_api(
    client: TestClient,  # noqa: F811
    factory: Factory,  # noqa: F811
    tmp_path: Path,
) -> None:
    flow = _screened(tmp_path)
    sample = set(calibration_sample(flow.store))
    paper = next(p for p in flow.store.list_papers() if p not in sample)
    flow.decide([(paper, "exclude", "I1", "a survey")], by=HUMAN)
    view = client.get("/projects/o/screening/overturns").json()
    assert [o["paper_id"] for o in view["overturns"]] == [paper]
    assert view["since_guide"] == 1 and view["batch"] == 5 and view["stale"] == 0
    refused = client.post("/projects/o/screening/rescreen", json={"by": HUMAN})
    assert (
        refused.status_code == 409 and "no screening guide is adopted" in refused.json()["detail"]
    )
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    assert client.get("/projects/o/screening/overturns").json()["stale"] == 29
    factory.scripts.append([FakeTurn.final(_output())])
    started = client.post("/projects/o/screening/rescreen", json={"by": HUMAN})
    assert started.status_code == 202, started.text
    done = _wait(client, started.json()["job_id"])
    assert done["state"] == "done" and done["result"]["ok"] is True, done
    assert client.get("/projects/o/screening/overturns").json()["stale"] == 0
    assert (
        client.as_user("filter-agent", "o")
        .post("/projects/o/screening/rescreen", json={"by": "filter-agent"})
        .status_code
        == 403
    )
