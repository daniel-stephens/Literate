"""The import endpoints (H8-2, #382)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from literate.core.flow import ProjectFlow
from literate.core.models import SearchRun
from literate.core.store import UnknownRecordError
from tests.api.backends import ApiBackend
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


def test_import_over_the_api(backend: ApiBackend, tmp_path: Path) -> None:
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    api = backend.client()
    response = api.post("/projects/demo/imports", json=_body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["records_in_file"], body["added"], body["status"]) == (3, 3, "awaiting_review")
    listed = api.get("/projects/demo/imports").json()["imports"]
    assert [(i["run_id"], i["database"], i["filters"]) for i in listed] == [
        (body["run_id"], "Scopus", "Article")
    ]
    assert "records" not in listed[0]


def test_an_import_whose_run_cannot_be_read_is_listed_as_missing(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GET /imports`` lists a merged import whose run cannot be read under ``missing``."""
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    api = backend.client()
    run_id = api.post("/projects/demo/imports", json=_body()).json()["run_id"]

    def gone(self: object, run_id: str) -> SearchRun:
        raise UnknownRecordError(f"no search run {run_id}")

    monkeypatch.setattr(type(backend.open("demo")), "read_search_run", gone)
    body = api.get("/projects/demo/imports").json()
    assert body["imports"] == []
    assert body["missing"] == [{"run_id": run_id, "reason": f"no search run {run_id}"}]


def test_a_refused_import_over_the_api_writes_nothing(backend: ApiBackend, tmp_path: Path) -> None:
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    api = backend.client()
    store = backend.open("demo")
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
        sender = api if body["by"] == "dana" else api.as_user(body["by"], "demo")
        response = sender.post("/projects/demo/imports", json=body)
        assert response.status_code == status, response.text
        assert words in response.text
    assert store.read("events") == before and store.list_search_runs() == []


def test_an_import_away_from_gather_upload_is_a_conflict(
    backend: ApiBackend, tmp_path: Path
) -> None:
    ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    response = backend.client().post("/projects/demo/imports", json=_body())
    assert response.status_code == 409 and "gather.upload" in response.json()["detail"]


def test_an_import_over_djangos_default_body_limit_is_accepted(
    backend: ApiBackend, tmp_path: Path
) -> None:
    """An export whose JSON body is over Django's default 2.5 MB is imported on the server."""
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    data = (FIXTURES / "scopus.csv").read_bytes() + b"\r\n" * (1024 * 1024)  # blank lines
    body = _body(content_base64=base64.b64encode(data).decode())
    assert len(str(body["content_base64"])) > 2_621_440
    response = backend.client().post("/projects/demo/imports", json=body)
    assert response.status_code == 200, response.text[:300]
    assert (response.json()["records_in_file"], response.json()["status"]) == (3, "awaiting_review")


def test_an_import_over_the_cap_is_a_422_with_a_detail(backend: ApiBackend, tmp_path: Path) -> None:
    """Over the export cap: 422 with a reason on the server (Django refuses the body itself)."""
    from literate.api.gather import MAX_EXPORT_BASE64

    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    body = _body(content_base64="A" * (MAX_EXPORT_BASE64 + 2 * 1024 * 1024))
    response = backend.client().post("/projects/demo/imports", json=body)
    assert response.status_code == 422
    assert "larger than" in response.json()["detail"]
    assert backend.open("demo").list_search_runs() == []
