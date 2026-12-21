"""The API while searching is switched off (H2-16a, #345)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.core.store import ProjectStore
from tests.api.backends import ApiBackend
from tests.api.test_run import client, factory  # noqa: F401  (fixtures)
from tests.stages.test_search import HUMAN, _to_gather_search

pytestmark = pytest.mark.search_off


@pytest.mark.parametrize("checkpoint", ["gather.search", "gather.snowball"])
def test_running_a_search_step_is_refused(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
    checkpoint: str,
) -> None:
    before = ProjectStore.open(tmp_path, "demo").read("events")
    response = client.post(f"/projects/demo/checkpoints/{checkpoint}/run", json={})
    assert response.status_code == 409
    assert "searching is switched off" in response.json()["detail"]
    assert ProjectStore.open(tmp_path, "demo").read("events") == before  # nothing recorded


def test_approving_queries_is_refused(client: TestClient) -> None:  # noqa: F811
    response = client.post(
        "/projects/demo/checkpoints/gather.search/approve-queries", json={"by": HUMAN}
    )
    assert response.status_code == 409
    assert "switched off" in response.json()["detail"]


def test_approving_upload_over_the_api_goes_to_filter(backend: ApiBackend, tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "upl", "Upload only", "scoping")
    _to_gather_search(flow, [])  # approves upload in the core; now the same over the API
    flow.go_back("gather.upload", "one more paper", by=HUMAN)
    api = backend.client()
    response = api.post("/projects/upl/checkpoints/gather.upload/approve", json={"by": HUMAN})
    assert response.is_success, response.text
    status = api.get("/projects/upl").json()
    assert (status["checkpoint"], status["status"]) == ("filter", "not_started")


def test_config_says_searching_is_off(backend: ApiBackend, tmp_path: Path) -> None:
    body = backend.client().get("/config").json()
    assert body["search"] is False
    assert body["search_env"] == "LITERATE_SEARCH"
    assert all(not c["ready"] and "switched off" in c["reason"] for c in body["connectors"])


def test_config_says_searching_is_on(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_SEARCH", "on")
    assert backend.client().get("/config").json()["search"] is True
