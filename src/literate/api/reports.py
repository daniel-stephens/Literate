"""The export, insights and report download endpoints (route group H10-4g of
``docs/port/routes.md``).

- ``POST /projects/{slug}/export``: write the PRISMA counts and diagram, BibTeX and CSV tables
  (``literate export``), under the project's write lock.
- ``GET  /projects/{slug}/insights``: the papers' flow and chart counts (read-only).
- ``GET  /projects/{slug}/reports``: the export files and the latest synthesis report.
- ``GET  /projects/{slug}/reports/{name}``: one of them as a download, streamed from the store.

The functions here hold the routes' logic for both servers; the FastAPI app (``app.py``) and
``literate_server.routes.reports`` only declare them. Nothing here imports a web framework.
"""

from __future__ import annotations

import io
import os
from collections.abc import Generator
from typing import Any, BinaryIO

from literate.api.context import ApiContext, RecordNotFoundError
from literate.core.insights import insights
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store, StoredFile
from literate.export.report import CHECKLIST_2020_FILES, EXPORT_FILES, export_all, export_files

REPORT_FILE = "report.md"
"""The name the latest synthesis report version is listed and downloaded under."""
REPORT_MEDIA_TYPES = {
    "json": "application/json; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "bib": "application/x-bibtex; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "zip": "application/zip",
}
DOWNLOAD_CHUNK_BYTES = 64 * 1024
"""How much of a report file one chunk of a download holds."""


def export(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``POST /export``: write the export files under the write lock; their paths and counts."""
    with ctx.writing(slug):
        files, counts = export_all(ctx.store(slug))
    return {"files": [f"reports/{f}" for f in files], "prisma": counts.model_dump(mode="json")}


def project_insights(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /insights``: the papers' flow and chart counts, each with the papers behind it."""
    return insights(ctx.store(slug)).model_dump(mode="json")


def _report_info(store: Store, name: str) -> StoredFile | None:
    """Size and time of a report file (the latest report version for :data:`REPORT_FILE`), or
    ``None`` if it has not been written."""
    if name == REPORT_FILE:
        versions = store.list_versions("report")
        return store.version_info("report", versions[-1]) if versions else None
    return store.report_artifact_info(name)


def list_reports(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /reports``: each export file and ``report.md``, with whether it has been written,
    its size and when, and the latest report version."""
    store = ctx.store(slug)
    files = []
    for name in (*export_files(store), REPORT_FILE):
        info = _report_info(store, name)
        files.append(
            {
                "name": name,
                "exists": info is not None,
                "bytes": info.size if info is not None else None,
                "modified": info.modified.isoformat() if info is not None else None,
            }
        )
    latest = store.list_versions("report")
    return {"files": files, "report_version": latest[-1] if latest else None}


def open_report(ctx: ApiContext, slug: str, name: str) -> tuple[BinaryIO, dict[str, str], str]:
    """``GET /reports/{name}``: the file opened (the caller closes it), the download's headers
    (disposition and length) and its media type. 404 for a name that is not a report file, or
    one not written yet."""
    if name not in (*EXPORT_FILES, *CHECKLIST_2020_FILES, REPORT_FILE):
        raise RecordNotFoundError(f"no report file {name!r}")
    store = ctx.store(slug)
    handle: BinaryIO | None = None
    if name == REPORT_FILE:
        latest = store.read_latest("report")
        handle = io.BytesIO(latest[1].encode("utf-8")) if latest is not None else None
    else:
        try:
            handle = store.open_report_artifact(name)
        except UnknownRecordError:
            handle = None
    if handle is None:
        raise RecordNotFoundError(f"{name} has not been written yet; export first")
    size = handle.seek(0, os.SEEK_END)
    handle.seek(0)
    headers = {
        "Content-Disposition": f'attachment; filename="{slug}-{name}"',
        "Content-Length": str(size),
    }
    return handle, headers, REPORT_MEDIA_TYPES[name.rsplit(".", 1)[-1]]


def download_chunks(handle: BinaryIO) -> Generator[bytes]:
    """The handle's bytes in chunks; it is closed when they run out (or the iterator is closed)."""
    try:
        while chunk := handle.read(DOWNLOAD_CHUNK_BYTES):
            yield chunk
    finally:
        handle.close()
