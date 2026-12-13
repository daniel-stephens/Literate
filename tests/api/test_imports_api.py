"""The import endpoints (H8-2, #382)."""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient

from literate.api.app import create_app
from literate.core.flow import ProjectFlow
from literate.core.store import ProjectStore
from tests.ingest.test_upload import HUMAN, _to_upload

FIXTURES = Path(__file__).parents[1] / "fixtures" / "exports"


def _body(**update: object) -> dict[str, object]:
    data = (FIXTURES / "scopus.csv").read_bytes()
    body: dict[str, object] = {
        "by": HUMAN,
        "file": "scopus.csv",
        "content_base64": base64.b64encode(data).decode(),
        "source": "Scopus",
        "query": "TITLE-ABS-KEY(screening)",
        "searched_on": "2026-12-01",
        "filters": "Article",
    }
    return {**body, **update}


def test_import_over_the_api(tmp_path: Path) -> None:
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    api = TestClient(create_app(tmp_path))
    response = api.post("/projects/demo/imports", json=_body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["records_in_file"], body["added"], body["status"]) == (3, 3, "awaiting_review")
    listed = api.get("/projects/demo/imports").json()["imports"]
    assert [(i["run_id"], i["database"], i["filters"]) for i in listed] == [
        (body["run_id"], "Scopus", "Article")
    ]
    assert "records" not in listed[0]


def test_a_refused_import_over_the_api_writes_nothing(tmp_path: Path) -> None:
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    api = TestClient(create_app(tmp_path))
    store = ProjectStore.open(tmp_path, "demo")
    before = store.read("events")
    missing_date = _body()
    del missing_date["searched_on"]
    for body, status, words in [
        (missing_date, 422, "searched_on"),
        (_body(source=""), 422, "name the source"),
        (_body(query=" "), 422, "give the query"),
        (_body(content_base64="not base64!"), 422, "not valid base64"),
        (_body(content_base64=base64.b64encode(b"Name\nx\n").decode()), 422, "no title column"),
        (_body(by="agent"), 422, "agent"),
    ]:
        response = api.post("/projects/demo/imports", json=body)
        assert response.status_code == status, response.text
        assert words in response.text
    assert store.read("events") == before and store.list_search_runs() == []


def test_an_import_away_from_gather_upload_is_a_conflict(tmp_path: Path) -> None:
    ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    response = TestClient(create_app(tmp_path)).post("/projects/demo/imports", json=_body())
    assert response.status_code == 409 and "gather.upload" in response.json()["detail"]


def test_an_import_whose_run_is_gone_is_listed_as_missing(tmp_path: Path) -> None:
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    api = TestClient(create_app(tmp_path))
    run_id = api.post("/projects/demo/imports", json=_body()).json()["run_id"]
    (ProjectStore.open(tmp_path, "demo").path / "searches" / f"{run_id}.json").unlink()
    body = api.get("/projects/demo/imports").json()
    assert body["imports"] == [] and body["missing"][0]["run_id"] == run_id
