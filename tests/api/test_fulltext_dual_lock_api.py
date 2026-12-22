"""The full-text and dual screening routes hold the project's write lock (H10-4d2, #498): on
the server, every write is refused while a run holds the project, and the reads still answer."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_runs import Runtimes, _env, _wait, client, runtimes  # noqa: F401  (fixtures)
from tests.stages.test_filter import _output, _to_filter, label_sample

HUMAN = "dana"
WRITES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("fulltext/run", {}),
    ("fulltext/decisions", {"by": HUMAN, "paper": "p1", "decision": "include", "reason": "x"}),
    ("fulltext/confirmations", {"by": HUMAN, "papers": ["p1"]}),
    ("fulltext/retrievals", {"by": HUMAN, "paper": "p1", "reason": "no copy"}),
    ("fulltext/studies", {"by": HUMAN, "reports": ["p1", "p2"], "primary": "p1"}),
    (
        "dual/adjudications",
        {"by": HUMAN, "paper": "p1", "decision": "include", "reason": "agreed"},
    ),
)
READS = ("fulltext", "dual")


def test_fulltext_and_dual_writes_wait_for_a_run_and_reads_answer(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    tmp_path: Path,
) -> None:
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
    events = len(backend.open("busy").read("events"))
    try:
        for path, body in WRITES:
            response = client.post(f"/projects/busy/{path}", json=body)
            assert response.status_code == 409, (path, response.text)
            assert "in progress" in response.json()["detail"], path
        for path in READS:
            assert client.get(f"/projects/busy/{path}").status_code == 200, path
        assert len(backend.open("busy").read("events")) == events  # nothing was written
    finally:
        release.set()
    assert _wait(client, "busy", job_id)["state"] == "done"
