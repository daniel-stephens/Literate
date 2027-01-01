"""The synthesis plan and certainty endpoints (issues #412 and #411, H8-6a, from #386)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.machine import AUTO_APPROVE_ENV
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_appraisal_api import _wait_sys
from tests.stages import test_synthesis_plan as stage

HUMAN = stage.HUMAN


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    stage.at_synthesis(tmp_path)

    def factory(name: str, tracker: CostTracker) -> Any:
        def turn(messages: Any) -> FakeTurn:
            if "<plan>" in (messages[0].content or ""):
                return FakeTurn.final(stage._output())
            if "Appraisal A1 (study S1" in (messages[0].content or ""):
                return FakeTurn.final(stage._rows(stage._domain("serious", ["ok-p-long"])))
            return FakeTurn.final(stage._plan())

        return FakeRuntime(turn, tracker)

    return backend.client(factory, raise_server_exceptions=False)


def _job(client: TestClient, path: str) -> dict[str, Any]:
    started = client.post(path, json={})
    assert started.status_code == 202, started.text
    return _wait_sys(client, started.json()["job_id"])


def test_run_edit_and_approve_a_plan_then_synthesise(client: TestClient) -> None:
    refused = client.post("/projects/sys/checkpoints/synthesis/run", json={})
    assert refused.status_code == 409 and "approve a synthesis plan" in refused.text
    first = client.get("/projects/sys/synthesis-plan").json()
    assert first["quality_scoring"] is True and "approve a synthesis plan" in first["blocked"]
    assert [o["id"] for o in first["outcomes"]] == ["O1", "O2"]
    no_plan = client.post("/projects/sys/certainty/run", json={})
    assert no_plan.status_code == 409  # and it says what is waiting, not "synthesis" (#444)
    assert "approve a synthesis plan before rating certainty" in no_plan.text
    assert _job(client, "/projects/sys/synthesis-plan/run")["result"]["version"] == 1
    edited = {**stage._plan(), "sensitivity": "None planned."}
    put = client.put("/projects/sys/synthesis-plan", json={"by": HUMAN, "plan": edited})
    assert put.json() == {"version": 2}
    bad = client.put("/projects/sys/synthesis-plan", json={"by": HUMAN, "plan": {"groups": []}})
    assert bad.status_code == 422
    approve = client.post("/projects/sys/synthesis-plan/approve", json={"by": HUMAN, "version": 2})
    assert approve.json()["approved"]["after_extraction"] is True
    assert _job(client, "/projects/sys/checkpoints/synthesis/run")["result"]["ok"] is True
    view = client.get("/projects/sys/synthesis-plan").json()
    assert view["latest"]["version"] == 2 and view["approved"]["version"] == 2
    assert view["latest"]["plan"]["sensitivity"] == "None planned."
    assert view["blocked"] is None
    wrong = client.as_user("agent", "sys").post(
        "/projects/sys/synthesis-plan/approve", json={"by": "agent", "version": 2}
    )
    assert wrong.status_code == 422
    assert _job(client, "/projects/sys/certainty/run")["result"]["version"] == 1
    body = {"by": HUMAN, "outcome": "O2", "level": "low", "reason": "small samples"}
    assert client.post("/projects/sys/certainty/override", json=body).json() == {"version": 2}
    view = client.get("/projects/sys/synthesis-plan").json()
    assert view["certainty"]["version"] == 2
    assert view["certainty"]["rows"][1]["override"]["reason"] == "small samples"
    lowest = client.post("/projects/sys/certainty/override", json={**body, "level": "lowest"})
    assert lowest.status_code == 422
    assert client.post("/projects/sys/checkpoints/synthesis/approve", json={"by": HUMAN}).is_success


def test_certainty_under_a_plan_that_no_longer_fits_is_refused(
    backend: ApiBackend, client: TestClient
) -> None:
    """``POST /certainty/run`` and ``/certainty/override`` answer 409 with the reason the web
    shows as "to draft again", once an amendment leaves the approved plan behind (#1033)."""
    assert _job(client, "/projects/sys/synthesis-plan/run")["result"]["version"] == 1
    client.post("/projects/sys/synthesis-plan/approve", json={"by": HUMAN, "version": 1})
    assert _job(client, "/projects/sys/certainty/run")["result"]["version"] == 1
    stage._amend_away_o2(backend.open("sys"))
    blocked = client.get("/projects/sys/synthesis-plan").json()["blocked"]
    assert blocked.startswith("synthesis plan v1 no longer fits protocol v2")
    run = client.post("/projects/sys/certainty/run", json={})
    assert run.status_code == 409 and blocked in run.text
    body = {"by": HUMAN, "outcome": "O1", "level": "low", "reason": "small samples"}
    override = client.post("/projects/sys/certainty/override", json=body)
    assert override.status_code == 409 and blocked in override.text
    assert client.get("/projects/sys/synthesis-plan").json()["certainty"]["version"] == 1


def test_a_scoping_project_has_no_plan(backend: ApiBackend, tmp_path: Path) -> None:
    client = backend.client(raise_server_exceptions=False)
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    run = client.post("/projects/demo/synthesis-plan/run", json={})
    assert run.status_code == 409 and "no synthesis plan" in run.text
    plan = {"by": HUMAN, "plan": stage._plan()}
    put = client.put("/projects/demo/synthesis-plan", json=plan)
    assert put.status_code == 409 and "no synthesis plan" in put.text
    approve = client.post("/projects/demo/synthesis-plan/approve", json={"by": HUMAN, "version": 1})
    assert approve.status_code == 409 and "no synthesis plan" in approve.text
    view = client.get("/projects/demo/synthesis-plan").json()
    assert view["quality_scoring"] is False and view["blocked"] is None
    assert view["latest"] is None and view["outcomes"] == []
