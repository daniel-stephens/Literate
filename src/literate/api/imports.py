"""Endpoints for importing a database export as a search record (H8-2, contract C10).

``POST /projects/{slug}/imports`` takes the export file as base64, so its exact bytes (and so its
SHA-256) reach the server, with the person's account of the search; the same rules as
``literate import`` apply (:func:`~literate.ingest.imports.import_export`). ``GET`` lists the
imports whose records were merged into the library.
"""

from __future__ import annotations

import base64
import binascii
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from literate.api.context import ApiContext
from literate.core.machine import ApprovalError
from literate.ingest.exports import ExportFormat
from literate.ingest.imports import (
    ImportRefusedError,
    SearchDetails,
    SourceType,
    import_export,
    imported_runs,
)
from literate.ingest.upload import UploadError

MAX_EXPORT_BYTES = 20 * 1024 * 1024
"""Largest export file one import may carry (decoded)."""


class ImportIn(BaseModel):
    """Body of an import: the file and the person's account of the search."""

    model_config = ConfigDict(extra="forbid")

    by: str
    file: str = Field(min_length=1, description="the export's file name, e.g. scopus.ris")
    content_base64: str = Field(min_length=1)
    source: str
    query: str
    searched_on: date
    platform: str | None = None
    limits: str | None = None
    filters: str | None = None
    source_type: SourceType = "database"
    format: ExportFormat | None = None
    """``None``: from the file's extension, else its content."""


def router(ctx: ApiContext) -> APIRouter:
    """The import endpoints, with the app's shared helpers."""
    api = APIRouter()

    @api.get("/projects/{slug}/imports")
    def list_imports(slug: str) -> dict[str, Any]:
        """The merged imports, without their records, and any whose run cannot be read."""
        with ctx.locked(slug):
            runs, missing = imported_runs(ctx.store(slug))
        return {
            "imports": [
                run.model_dump(mode="json", exclude={"records", "raw_ids"}) for run in runs
            ],
            "missing": [{"run_id": run_id, "reason": reason} for run_id, reason in missing],
        }

    @api.post("/projects/{slug}/imports")
    def create_import(slug: str, body: ImportIn) -> dict[str, Any]:
        """Import one export at ``gather.upload``; 422 with the reason when refused."""
        if len(body.content_base64) > MAX_EXPORT_BYTES * 4 // 3 + 4:
            raise HTTPException(422, f"the export is larger than {MAX_EXPORT_BYTES // 2**20} MB")
        try:
            data = base64.b64decode(body.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(422, "content_base64 is not valid base64") from exc
        details = SearchDetails(
            source=body.source,
            query=body.query,
            searched_on=body.searched_on,
            platform=body.platform,
            limits=body.limits,
            filters=body.filters,
            source_type=body.source_type,
        )
        with ctx.writing(slug):
            flow = ctx.flow(slug)
            try:
                report = import_export(flow, body.file, data, details, body.by, body.format)
            except (ImportRefusedError, UploadError, ApprovalError) as exc:
                raise HTTPException(422, str(exc)) from exc
            return {
                **report.model_dump(mode="json"),
                "checkpoint": flow.machine.current_checkpoint,
                "status": flow.machine.status,
            }

    return api
