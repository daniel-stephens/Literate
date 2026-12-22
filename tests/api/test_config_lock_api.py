"""The configuration routes and the write lock (H10-4h, #496): on both servers, a review's config
is not changed while a run holds the project, while reading it and the connection checks, which
take no lock, still answer; and a NUL is refused before anything is written or called."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.runtime.fake import FakeTurn
from tests.api.backends import ApiBackend
from tests.api.test_review_config_api import _factories
from tests.api.test_runs import Runtimes, _env, _wait, client, runtimes  # noqa: F401  (fixtures)
from tests.stages.test_filter import _output, _to_filter, label_sample

HUMAN = "dana"


def _no_network_llm_check(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def fake_check(*args: Any) -> dict[str, Any]:
        calls.append(args)
        return {"runtime": "local", "active": True}

    monkeypatch.setattr("literate.api.config.check_llm", fake_check)
    return calls


def test_the_config_waits_for_a_run_and_reads_and_checks_answer(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    runtimes: Runtimes,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _factories(monkeypatch, {"arxiv": 5})
    _no_network_llm_check(monkeypatch)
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
        put = client.put("/projects/busy/config", json={"by": HUMAN, "model": "gpt-4.1"})
        assert put.status_code == 409 and "in progress" in put.json()["detail"]
        assert client.get("/projects/busy/config").json()["model"] is None
        assert client.get("/config").status_code == 200
        checked = client.post("/config/connectors/check", json={"names": ["arxiv"]})
        assert checked.status_code == 200 and checked.json()["connectors"][0]["status"] == "ok"
        llm = client.post("/config/llm/check", json={"runtime": "local"})
        assert llm.status_code == 200 and llm.json()["active"] is True
        assert len(backend.open("busy").read("events")) == events  # nothing was written
    finally:
        release.set()
    assert _wait(client, "busy", job_id)["state"] == "done"


def test_a_nul_is_refused_before_anything_is_written_or_called(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _no_network_llm_check(monkeypatch)
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    events = len(backend.open("demo").read("events"))
    put = client.put("/projects/demo/config", json={"by": HUMAN, "model": "gpt\x00"})
    assert put.status_code == 422 and "NUL" in put.json()["detail"]
    assert backend.open("demo").read_config_text() is None
    assert len(backend.open("demo").read("events")) == events
    llm = client.post("/config/llm/check", json={"runtime": "local", "model": "llama\x00"})
    assert llm.status_code == 422 and "NUL" in llm.json()["detail"]
    assert calls == []
