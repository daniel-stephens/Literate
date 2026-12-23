"""The screening routes hold the project's write lock (H10-4d1, #497): on the server, every
write is refused while a run holds the project, and the reads still answer."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.core.guide import screening_notes, write_guide
from literate.core.learning import HOLDOUT_ACCEPTED
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_runs import Runtimes, _env, _wait, client, runtimes  # noqa: F401  (fixtures)
from tests.stages.test_filter import _output, _to_filter, label_sample

HUMAN = "dana"
WRITES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    (
        "post",
        "decisions",
        {"by": HUMAN, "rows": [{"paper": "p1", "decision": "include", "reason": "x"}]},
    ),
    ("post", "confirmations", {"by": HUMAN}),
    ("post", "screening/guide/draft", {}),
    ("put", "screening/guide", {"by": HUMAN, "rules": []}),
    ("post", "screening/guide/adopt", {"by": HUMAN, "version": 1}),
    ("post", "screening/check/accept", {"by": HUMAN, "reason": "fine"}),
    ("post", "screening/miss-rate", {"by": HUMAN}),
    ("post", "screening/rescreen", {"by": HUMAN}),
    ("post", "screening/rounds", {}),
    ("post", "screening/notes", {"by": HUMAN, "text": "a note"}),
)
READS = (
    "screening/guide",
    "screening/guide/1",
    "screening/overturns",
    "screening/rounds",
    "screening/notes",
)


def test_screening_writes_wait_for_a_run_and_reads_answer(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    tmp_path: Path,
) -> None:
    flow = ProjectFlow.create(tmp_path, "busy", "Busy", "scoping")
    _to_filter(flow, start=False)
    label_sample(flow)
    write_guide(flow.store, [{"criterion": "general", "text": "Surveys are out."}], by=HUMAN)
    started, release = threading.Event(), threading.Event()

    def blocking(messages: list[Any]) -> FakeTurn:
        started.set()
        assert release.wait(5)
        return FakeTurn.final(_output())

    runtimes.script = blocking
    job_id = client.post("/projects/busy/checkpoints/filter/run", json={}).json()["job_id"]
    assert started.wait(5)
    store = backend.open("busy")
    notes, guides = screening_notes(store), store.list_versions("guide")
    events = len(store.read("events"))
    people = [d for d in store.read("decisions") if d.by == HUMAN]
    try:
        for method, path, body in WRITES:
            response = getattr(client, method)(f"/projects/busy/{path}", json=body)
            assert response.status_code == 409, (path, response.text)
            assert "in progress" in response.json()["detail"], path
        for path in READS:
            assert client.get(f"/projects/busy/{path}").status_code == 200, path
        assert len(backend.open("busy").read("events")) == events  # no event while refused
    finally:
        release.set()
    assert _wait(client, "busy", job_id)["state"] == "done"
    store = backend.open("busy")
    assert screening_notes(store) == notes  # nothing was written
    assert store.list_versions("guide") == guides
    # neither the refused decision nor a confirmation was recorded (the run records the agent's)
    assert [d for d in store.read("decisions") if d.by == HUMAN] == people
    assert not any(e.kind == HOLDOUT_ACCEPTED for e in store.read("events"))


def test_a_miss_rate_check_over_the_api(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    # H13-9a: start a check, screen its sample with ordinary decisions, read the estimate
    from literate.core.models import PaperRecord
    from tests.core.test_calibration import _agent

    flow = ProjectFlow.create(tmp_path, "miss", "Miss", "scoping")
    papers = tuple(PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}") for n in range(12))
    _to_filter(flow, start=False, papers=papers)
    url = "/projects/miss/screening/miss-rate"
    nothing = client.post(url, json={"by": HUMAN})
    assert nothing.status_code == 409 and "nothing to check" in nothing.json()["detail"]
    for n in range(12):
        _agent(flow, f"p-{n:02d}", "include" if n < 4 else "exclude")
    assert "miss_rate" not in client.get("/projects/miss/checkpoints/filter").json()
    assert client.post(url, json={"by": HUMAN, "size": 0}).status_code == 422
    agent = client.as_user("filter-agent", "miss").post(url, json={"by": "filter-agent"})
    assert agent.status_code == 403  # an account named like an agent (literate_server.actor)
    assert "miss_rate" not in client.get("/projects/miss/checkpoints/filter").json()
    started = client.post(url, json={"by": HUMAN, "size": 5})
    assert started.status_code == 200, started.text
    check = started.json()
    assert len(check["sample"]) == 5 and check["population"] == 8
    assert check["remaining"] == check["sample"] and not check["complete"]
    assert check["rate"] is None and check["recall"] is None
    again = client.post(url, json={"by": HUMAN})
    assert again.status_code == 409 and "still has 5 papers" in again.json()["detail"]
    rows = [{"paper": p, "decision": "exclude", "reason": "out"} for p in check["sample"][:4]]
    rows.append({"paper": check["sample"][4], "decision": "include", "reason": "fits"})
    assert (
        client.post("/projects/miss/decisions", json={"by": HUMAN, "rows": rows}).status_code == 200
    )
    shown = client.get("/projects/miss/checkpoints/filter").json()["miss_rate"]
    assert shown["complete"] and shown["remaining"] == []
    assert shown["misses"] == [check["sample"][4]] and shown["rate"] == 0.2
    assert shown["included"] == 5 and shown["unchecked_excludes"] == 3
    assert shown["recall"] == 5 / (5 + 0.2 * 3)
