"""The appraisal endpoints (issue #385, H8-5a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.machine import AUTO_APPROVE_ENV
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.api.backends import ApiBackend
from tests.stages import test_appraisal as stage

HUMAN = stage.HUMAN
LEAVE_OUT: set[str] = set()
"""Item ids the fake agent leaves out of its output; a test fills it and empties it again."""


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    stage.at_appraisal(tmp_path)

    def factory(name: str, tracker: CostTracker) -> Any:
        def turn(messages: Any) -> FakeTurn:
            study = "s1" if "Report id: a" in (messages[0].content or "") else "c"
            output = stage._output(study)
            output["judgements"] = [
                j for j in output["judgements"] if j["item_id"] not in LEAVE_OUT
            ]
            return FakeTurn.final(output)

        return FakeRuntime(turn, tracker)

    return backend.client(factory, raise_server_exceptions=False)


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
    agent = client.as_user("appraisal-agent", "sys").post(
        "/projects/sys/appraisal/confirm",
        json={"by": "appraisal-agent", "study": "s1", "item": "4"},
    )
    assert agent.status_code == 403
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


def test_a_scoping_project_has_no_appraisal(backend: ApiBackend, tmp_path: Path) -> None:
    client = backend.client(raise_server_exceptions=False)
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    view = client.get("/projects/demo/appraisal")
    assert view.status_code == 422 and "no appraisal stage" in view.json()["detail"]


def test_a_person_judges_an_item_left_to_them_and_corrects_a_design(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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

    client = backend.client(factory, raise_server_exceptions=False)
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


WRITES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("run", {}),
    ("confirm", {"by": HUMAN, "study": "s1", "item": "1"}),
    ("confirm-study", {"by": HUMAN, "study": "s1"}),
    ("override", {"by": HUMAN, "study": "c", "item": "1", "judgement": "no", "reason": "r"}),
    ("design", {"by": HUMAN, "study": "c", "design": "case study", "reason": "one team"}),
)


def test_appraisal_writes_wait_for_a_run_and_the_view_answers(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H10-4f (#494): on the server every appraisal write is refused while the agent's run
    holds the project, and nothing is written; the view still answers."""
    import threading

    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    stage.at_appraisal(tmp_path)
    started, release = threading.Event(), threading.Event()

    def factory(name: str, tracker: CostTracker) -> Any:
        def turn(messages: Any) -> FakeTurn:
            started.set()
            assert release.wait(5)
            study = "s1" if "Report id: a" in (messages[0].content or "") else "c"
            return FakeTurn.final(stage._output(study))

        return FakeRuntime(turn, tracker)

    client = backend.client(factory, raise_server_exceptions=False)
    job_id = client.post("/projects/sys/appraisal/run", json={}).json()["job_id"]
    assert started.wait(5)
    try:
        events = len(backend.open("sys").read("events"))
        appraisals = len(backend.open("sys").read("appraisals"))
        for path, body in WRITES:
            response = client.post(f"/projects/sys/appraisal/{path}", json=body)
            assert response.status_code == 409, (path, response.text)
            assert "in progress" in response.json()["detail"], path
        assert client.get("/projects/sys/appraisal").status_code == 200
        assert len(backend.open("sys").read("events")) == events
        assert len(backend.open("sys").read("appraisals")) == appraisals
    finally:
        release.set()
    assert _wait_sys(client, job_id)["state"] == "done"


def test_a_nul_in_an_appraisal_body_is_refused_before_anything_runs(
    backend: ApiBackend, client: TestClient
) -> None:
    """H10-4f (#494): Postgres cannot store a NUL, so the server refuses it (422) before the
    lock, the agent's paid run, or any write."""
    events = len(backend.open("sys").read("events"))
    nul: dict[str, dict[str, Any]] = {
        "run": {"request": "a\x00b"},
        "confirm": {"item": "1\x00"},
        "confirm-study": {"study": "s1\x00"},
        "override": {"reason": "r\x00"},
        "design": {"design": "case\x00study"},
    }
    for path, body in WRITES:
        response = client.post(f"/projects/sys/appraisal/{path}", json={**body, **nul[path]})
        assert response.status_code == 422, (path, response.text)
        assert "NUL" in response.json()["detail"], path
    assert len(backend.open("sys").read("events")) == events  # no run, no correction
    assert backend.open("sys").read("appraisals") == []


def test_the_view_gives_a_persons_earlier_judgement_beside_a_new_draft(client: TestClient) -> None:
    """#395 R1-5: after a send-back the agent's new run replaces every item; the view gives the
    person's judgement from before that run with the new draft, and none where nothing was lost."""

    def s1() -> dict[str, Any]:
        view = client.get("/projects/sys/appraisal").json()
        study = next(s for s in view["studies"] if s["study_id"] == "s1")
        return {j["item_id"]: j for j in study["judgements"]}

    def run() -> None:
        started = client.post("/projects/sys/appraisal/run", json={})
        assert started.status_code == 202
        assert _wait_sys(client, started.json()["job_id"])["result"]["ok"] is True

    run()
    assert {j["earlier"] for j in s1().values()} == {None}  # a first run: nothing earlier
    post = client.post
    override = {"by": HUMAN, "study": "s1", "item": "4", "judgement": "no", "reason": "my own view"}
    assert post("/projects/sys/appraisal/override", json=override).status_code == 200
    confirmed = {"by": HUMAN, "study": "s1", "item": "3"}
    assert post("/projects/sys/appraisal/confirm", json=confirmed).status_code == 200
    now = s1()
    assert now["4"]["by"] == HUMAN and now["4"]["earlier"] is None  # theirs is current: no loss
    quoted = {
        **override,
        "item": "5",
        "judgement": "yes",
        "quote": "Our aim is to measure the effect",
        "paper": "b",  # the study's second report, not the one the agent quotes
        "page": 1,
    }
    assert post("/projects/sys/appraisal/override", json=quoted).status_code == 200
    gone = {**override, "item": "6", "reason": "the agent will leave this one out"}
    assert post("/projects/sys/appraisal/override", json=gone).status_code == 200
    for study in ("s1", "c"):
        done = post("/projects/sys/appraisal/confirm-study", json={"by": HUMAN, "study": study})
        assert done.status_code == 200
    sent = post(
        "/projects/sys/checkpoints/appraisal/send-back", json={"by": HUMAN, "note": "look again"}
    )
    assert sent.is_success, sent.text
    LEAVE_OUT.add("6")
    try:
        started = post("/projects/sys/appraisal/run", json={})
        _wait_sys(client, started.json()["job_id"])
    finally:
        LEAVE_OUT.clear()
    after = s1()
    assert after["4"]["by"] == "appraisal-agent"  # the new draft replaced the override
    earlier = after["4"]["earlier"]
    assert earlier["at"] and {k: v for k, v in earlier.items() if k != "at"} == {
        "judgement": "no",
        "reason": "my own view",
        "quote": None,
        "paper_id": "a",
        "page": None,
        "quote_check": None,
        "by": HUMAN,
        "confirmed": False,
    }
    # a quote keeps its report, page and check: report b here, while the new draft is on a
    five = after["5"]["earlier"]
    assert (five["quote"], five["paper_id"], five["page"], five["quote_check"]) == (
        "Our aim is to measure the effect",
        "b",
        1,
        "exact",
    )
    # an item the new run left for a person carries the earlier override too
    view = client.get("/projects/sys/appraisal").json()
    study = next(s for s in view["studies"] if s["study_id"] == "s1")
    (gap,) = [g for g in study["needs_person"] if g["item_id"] == "6"]
    assert "6" not in after and gap["earlier"]["reason"] == "the agent will leave this one out"
    assert gap["earlier"]["by"] == HUMAN and gap["earlier"]["confirmed"] is False
    assert after["3"]["earlier"]["confirmed"] is True and after["3"]["earlier"]["by"] == HUMAN
    assert after["1"]["earlier"]["confirmed"] is True  # from confirm-study
    # the person judges item 4 again: theirs is current and the earlier one is not repeated
    assert post("/projects/sys/appraisal/override", json=override).status_code == 200
    assert s1()["4"]["earlier"] is None
