"""The appraisal endpoints (issue #385, H8-5a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.core.machine import AUTO_APPROVE_ENV
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.stages import test_appraisal as stage

HUMAN = stage.HUMAN


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    stage.at_appraisal(tmp_path)

    def factory(name: str, tracker: CostTracker) -> Any:
        def turn(messages: Any) -> FakeTurn:
            study = "s1" if "Report id: a" in (messages[0].content or "") else "c"
            return FakeTurn.final(stage._output(study))

        return FakeRuntime(turn, tracker)

    return TestClient(create_app(tmp_path, runtime_factory=factory), raise_server_exceptions=False)


def test_run_confirm_override_and_approve(client: TestClient) -> None:
    assert (
        client.post(
            "/projects/sys/appraisal/confirm-study", json={"by": HUMAN, "study": "c"}
        ).status_code
        == 422
    )
    started = client.post("/projects/sys/appraisal/run", json={})
    assert started.status_code == 202
    job = _wait_sys(client, started.json()["job_id"])
    assert job["result"]["ok"] is True
    view = client.get("/projects/sys/appraisal").json()
    assert view["tool"]["id"] == "se-quality-2008"
    s1 = next(s for s in view["studies"] if s["study_id"] == "s1")
    assert s1["design"] == "controlled experiment" and s1["confirmed"] == 0
    assert [j["item_id"] for j in s1["judgements"]][:1] == ["3"]  # unquoted answers first
    refused = client.post("/projects/sys/checkpoints/appraisal/approve", json={"by": HUMAN})
    assert refused.status_code == 409 and "not confirmed" in refused.json()["detail"]
    one = client.post(
        "/projects/sys/appraisal/confirm", json={"by": HUMAN, "study": "s1", "item": "3"}
    )
    assert one.status_code == 200 and one.json()["recorded"]["confirms"]
    bad = client.post(
        "/projects/sys/appraisal/override",
        json={"by": HUMAN, "study": "s1", "item": "4", "judgement": "maybe", "reason": "r"},
    )
    assert bad.status_code == 422 and "not one of" in bad.json()["detail"]
    agent = client.post(
        "/projects/sys/appraisal/confirm",
        json={"by": "appraisal-agent", "study": "s1", "item": "4"},
    )
    assert agent.status_code == 422
    made = client.post(
        "/projects/sys/appraisal/override",
        json={
            "by": HUMAN,
            "study": "s1",
            "item": "4",
            "judgement": "no",
            "reason": "not justified",
        },
    )
    assert made.status_code == 200 and made.json()["recorded"]["judgement"] == "no"
    for study in ("s1", "c"):
        done = client.post(
            "/projects/sys/appraisal/confirm-study", json={"by": HUMAN, "study": study}
        )
        assert done.status_code == 200 and done.json()["skipped"] == []
    assert client.post("/projects/sys/checkpoints/appraisal/approve", json={"by": HUMAN}).is_success
    late = client.post(
        "/projects/sys/appraisal/confirm", json={"by": HUMAN, "study": "c", "item": "1"}
    )
    assert late.status_code == 409  # judgements are recorded at appraisal only
    again = client.post("/projects/sys/appraisal/run", json={})
    assert again.status_code == 409


def _wait_sys(client: TestClient, job_id: str) -> dict[str, Any]:
    import time

    for _ in range(500):
        state = client.get(f"/projects/sys/jobs/{job_id}").json()
        if state["state"] != "running":
            return dict(state)
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_a_scoping_project_has_no_appraisal(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path), raise_server_exceptions=False)
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    view = client.get("/projects/demo/appraisal")
    assert view.status_code == 422 and "no appraisal stage" in view.json()["detail"]


def test_a_person_judges_an_item_left_to_them_and_corrects_a_design(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #427: item 11 without its quote is left to the person, who judges it here."""
    from tests.stages.test_appraisal_salvage import _salvaged

    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    stage.at_appraisal(tmp_path)

    def factory(name: str, tracker: CostTracker) -> Any:
        def turn(messages: Any) -> FakeTurn:
            study = "s1" if "Report id: a" in (messages[0].content or "") else "c"
            return FakeTurn.final(_salvaged(study, 0))

        return FakeRuntime(turn, tracker)

    client = TestClient(
        create_app(tmp_path, runtime_factory=factory), raise_server_exceptions=False
    )
    job = _wait_sys(client, client.post("/projects/sys/appraisal/run", json={}).json()["job_id"])
    assert job["result"]["ok"] is True
    view = client.get("/projects/sys/appraisal").json()
    c = next(s for s in view["studies"] if s["study_id"] == "c")
    assert [g["item_id"] for g in c["needs_person"]] == ["10", "11"]
    assert "needs a quote" in c["needs_person"][1]["reason"]
    for study in ("s1", "c"):
        client.post("/projects/sys/appraisal/confirm-study", json={"by": HUMAN, "study": study})
    refused = client.post("/projects/sys/checkpoints/appraisal/approve", json={"by": HUMAN})
    assert refused.status_code == 409 and "c 10" in refused.json()["detail"]
    for item in ("10", "11"):
        made = client.post(
            "/projects/sys/appraisal/override",
            json={"by": HUMAN, "study": "c", "item": item, "judgement": "no", "reason": "absent"},
        )
        assert made.status_code == 200
    view = client.get("/projects/sys/appraisal").json()
    c = next(s for s in view["studies"] if s["study_id"] == "c")
    assert c["needs_person"] == [] and c["confirmed"] == 11
    blank = client.post(
        "/projects/sys/appraisal/design",
        json={"by": HUMAN, "study": "c", "design": "case study", "reason": ""},
    )
    assert blank.status_code == 422
    fixed = client.post(
        "/projects/sys/appraisal/design",
        json={"by": HUMAN, "study": "c", "design": "case study", "reason": "one team"},
    )
    assert fixed.status_code == 200 and fixed.json()["recorded"]["design"] == "case study"
    assert client.post("/projects/sys/checkpoints/appraisal/approve", json={"by": HUMAN}).is_success
