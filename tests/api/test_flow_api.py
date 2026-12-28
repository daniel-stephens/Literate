"""``GET /projects/{slug}/flow`` over the API (#965)."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from tests.api.test_runs import Runtimes, _env, client, runtimes  # noqa: F401  (the fixtures)


def test_the_flow_of_a_new_review(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    ProjectFlow.create(tmp_path, "fl", "Flow", "systematic")
    found = client.get("/projects/fl/flow")
    assert found.status_code == 200, found.text
    body = found.json()
    assert body["library"] == {"count": 0, "ids": []}
    assert body["full_text"]["sought"] == {"count": 0, "ids": []}
    assert body["included"] is None and body["review"] is None
    assert body["report"] == {"version": None, "state": "not_started"}
    assert client.get("/projects/nope/flow").status_code == 404
