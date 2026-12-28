"""The API with the search steps taken out (#973): Gather ends at the upload, running a search
step is refused with the reason, and a project stored with searches reads as before."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from literate.core.flow import SEARCH_REMOVED, ProjectFlow
from literate.core.models import PaperRecord
from tests.api.backends import ApiBackend
from tests.api.test_run import client, factory  # noqa: F401  (fixtures)
from tests.fixtures.searched_project import load_searched
from tests.stages.gather_helpers import HUMAN, to_filter, to_upload_review


@pytest.mark.parametrize("checkpoint", ["gather.search", "gather.snowball"])
def test_running_a_search_step_is_refused(
    backend: ApiBackend,
    client: TestClient,  # noqa: F811
    tmp_path: Path,
    checkpoint: str,
) -> None:
    before = backend.open("demo").read("events")
    response = client.post(f"/projects/demo/checkpoints/{checkpoint}/run", json={})
    assert response.status_code == 409
    assert response.json()["detail"] == f"cannot run {checkpoint}: {SEARCH_REMOVED}"
    assert backend.open("demo").read("events") == before  # nothing recorded


def test_approving_upload_over_the_api_goes_to_filter(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LITERATE_SEARCH", "on")  # the old switch opens nothing any more
    flow = ProjectFlow.create(tmp_path, "upl", "Upload only", "scoping")
    to_filter(flow, [PaperRecord(id="p-one", title="An uploaded paper")])
    flow.go_back("gather.upload", "one more paper", by=HUMAN)
    api = backend.client()
    response = api.post("/projects/upl/checkpoints/gather.upload/approve", json={"by": HUMAN})
    assert response.is_success, response.text
    status = api.get("/projects/upl").json()
    assert (status["checkpoint"], status["status"]) == ("filter", "not_started")
    assert status["search"] is False


def test_approving_an_empty_library_is_refused(backend: ApiBackend, tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "empty", "Empty", "scoping")
    to_upload_review(flow, [])
    response = backend.client().post(
        "/projects/empty/checkpoints/gather.upload/approve", json={"by": HUMAN}
    )
    assert response.status_code == 409
    assert "the library is empty" in response.json()["detail"]
    assert flow.machine.current_checkpoint == "gather.upload"


@pytest.mark.parametrize("switch", ["on", None])
def test_config_says_there_is_no_searching(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str | None
) -> None:
    if switch is None:
        monkeypatch.delenv("LITERATE_SEARCH", raising=False)
    else:
        monkeypatch.setenv("LITERATE_SEARCH", switch)
    body = backend.client().get("/config").json()
    assert body["search"] is False and "search_env" not in body


def test_a_searched_project_reads_over_the_api(backend: ApiBackend, tmp_path: Path) -> None:
    load_searched(tmp_path, "old")
    api = backend.client()
    status = api.get("/projects/old").json()
    assert (status["checkpoint"], status["papers"], status["search"]) == ("filter", 8, False)
    search = api.get("/projects/old/checkpoints/gather.search").json()
    assert search["document"] == "query_plan" and search["queries_approved_by"] == "rosa"
    assert len(search["runs"]) == 2
    assert search["identification"]["records_from_databases"] == 6
    snowball = api.get("/projects/old/checkpoints/gather.snowball").json()
    assert snowball["document"] == "snowball" and snowball["records_from_citation_searching"] == 1
    run_id = search["runs"][0]["run_id"]
    run = api.get(f"/projects/old/searches/{run_id}")
    assert run.status_code == 200, run.text
    assert run.json()["run_id"] == run_id
