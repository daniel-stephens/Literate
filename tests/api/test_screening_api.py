"""The screening routes hold the project's write lock (H10-4d1, #497): on both servers, every
write is refused while a run holds the project, and the reads still answer."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.core.guide import screening_notes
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
    ("post", "screening/rescreen", {"by": HUMAN}),
    ("post", "screening/rounds", {}),
    ("post", "screening/notes", {"by": HUMAN, "text": "a note"}),
)
READS = ("screening/guide", "screening/overturns", "screening/rounds", "screening/notes")


def test_screening_writes_wait_for_a_run_and_reads_answer(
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
    store = backend.open("busy")
    notes, guides = screening_notes(store), store.list_versions("guide")
    try:
        for method, path, body in WRITES:
            response = getattr(client, method)(f"/projects/busy/{path}", json=body)
            assert response.status_code == 409, (path, response.text)
            assert "in progress" in response.json()["detail"], path
        for path in READS:
            assert client.get(f"/projects/busy/{path}").status_code == 200, path
    finally:
        release.set()
    assert _wait(client, "busy", job_id)["state"] == "done"
    store = backend.open("busy")
    assert screening_notes(store) == notes  # nothing was written
    assert store.list_versions("guide") == guides
