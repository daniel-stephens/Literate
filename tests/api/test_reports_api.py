"""Listing and downloading the exports and the report (issue H5-7)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.api.context import file_chunks
from literate.api.reports import DOWNLOAD_CHUNK_BYTES
from literate.core.flow import ProjectFlow
from literate.export.report import EXPORT_FILES
from tests.api.backends import ApiBackend

HUMAN = "dana"


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path) -> TestClient:
    return backend.client(raise_server_exceptions=False)


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    from tests.stages.test_review import _to_review

    flow = ProjectFlow.create(tmp_path, "rev", "Review", "scoping")
    _to_review(flow, start=False, blank=False)
    return flow


def test_nothing_is_written_before_an_export(client: TestClient, flow: ProjectFlow) -> None:
    listed = client.get("/projects/rev/reports")
    assert listed.status_code == 200
    body = listed.json()
    assert [f["name"] for f in body["files"]] == [*EXPORT_FILES, "report.md"]
    assert all(
        f == {"name": f["name"], "exists": False, "bytes": None, "modified": None}
        for f in body["files"]
    )
    assert body["report_version"] is None
    missing = client.get("/projects/rev/reports/charting.csv")
    assert missing.status_code == 404 and "export first" in missing.json()["detail"]
    assert client.get("/projects/rev/reports/report.md").status_code == 404


def test_an_export_is_listed_and_each_file_downloads(client: TestClient, flow: ProjectFlow) -> None:
    assert client.post("/projects/rev/export").status_code == 200
    files = {f["name"]: f for f in client.get("/projects/rev/reports").json()["files"]}
    assert all(files[name]["exists"] and files[name]["bytes"] > 0 for name in EXPORT_FILES)
    assert files["screening.csv"]["modified"].endswith("+00:00")
    assert not files["report.md"]["exists"]
    got = client.get("/projects/rev/reports/screening.csv")
    assert got.status_code == 200
    assert got.headers["content-type"] == "text/csv; charset=utf-8"
    assert got.headers["content-disposition"] == 'attachment; filename="rev-screening.csv"'
    assert got.text == flow.store.read_report_artifact("screening.csv")
    kinds = {
        "prisma.json": "application/json",
        "prisma.md": "text/markdown",
        "references.bib": "application/x-bibtex",
        "charting.csv": "text/csv",
        "methods.md": "text/markdown",
        "availability.zip": "application/zip",
    }
    for name, kind in kinds.items():
        assert client.get(f"/projects/rev/reports/{name}").headers["content-type"].startswith(kind)
    archive = client.get("/projects/rev/reports/availability.zip")  # binary, streamed
    assert archive.content == flow.store.read_report_artifact_bytes("availability.zip")
    assert archive.headers["content-length"] == str(files["availability.zip"]["bytes"])


def test_a_download_closes_the_stores_handle(
    client: TestClient, flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handle ``open_report`` gave is closed once the body is sent, on the server."""
    from literate.api import reports

    assert client.post("/projects/rev/export").status_code == 200
    opened: list[Any] = []
    real = reports.open_report

    def spy(*args: Any) -> Any:
        handle, headers, media_type = real(*args)
        opened.append(handle)
        return handle, headers, media_type

    monkeypatch.setattr(reports, "open_report", spy)
    got = client.get("/projects/rev/reports/availability.zip")
    assert got.content == flow.store.read_report_artifact_bytes("availability.zip")
    assert len(opened) == 1 and opened[0].closed


def test_a_download_is_read_in_chunks_and_the_file_closed() -> None:
    handle = io.BytesIO(b"x" * (2 * DOWNLOAD_CHUNK_BYTES + 1))
    chunks = list(file_chunks(handle, DOWNLOAD_CHUNK_BYTES))
    assert [len(c) for c in chunks] == [DOWNLOAD_CHUNK_BYTES, DOWNLOAD_CHUNK_BYTES, 1]
    assert handle.closed
    early = io.BytesIO(b"x" * (2 * DOWNLOAD_CHUNK_BYTES))
    stream = file_chunks(early, DOWNLOAD_CHUNK_BYTES)
    next(stream)
    stream.close()  # a client that disconnects part way
    assert early.closed


def test_report_md_is_the_latest_report_version(client: TestClient, flow: ProjectFlow) -> None:
    flow.store.write_version("report", "# First\n")
    flow.store.write_version("report", "# Second\n")
    listed = client.get("/projects/rev/reports").json()
    assert listed["report_version"] == 2
    got = client.get("/projects/rev/reports/report.md")
    assert got.status_code == 200 and got.text == "# Second\n"
    assert got.headers["content-disposition"] == 'attachment; filename="rev-report.md"'


@pytest.mark.parametrize(
    "name", ["events.jsonl", "report.v001.md", "papers.csv.bak", "project.yaml"]
)
def test_only_known_files_can_be_downloaded(
    client: TestClient, flow: ProjectFlow, name: str
) -> None:
    assert client.get(f"/projects/rev/reports/{name}").status_code == 404


def test_an_unknown_project_is_a_404(client: TestClient) -> None:
    assert client.get("/projects/nope/reports").status_code == 404
    assert client.get("/projects/nope/reports/prisma.json").status_code == 404
