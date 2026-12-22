"""Endpoints for importing a database export as a search record (H8-2, contract C10).

``POST /projects/{slug}/imports`` takes the export file as base64, so its exact bytes (and so its
SHA-256) reach the server, with the person's account of the search; the same rules as
``literate import`` apply (:func:`~literate.ingest.imports.import_export`). ``GET`` lists the
imports whose records were merged into the library. The logic is in :mod:`literate.api.gather`,
which the Django server calls too.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from literate.api import gather
from literate.api.context import ApiContext
from literate.api.gather import MAX_EXPORT_BYTES, ImportIn

__all__ = ["MAX_EXPORT_BYTES", "ImportIn", "router"]


def router(ctx: ApiContext) -> APIRouter:
    """The import endpoints, with the app's shared helpers."""
    api = APIRouter()

    @api.get("/projects/{slug}/imports")
    def list_imports(slug: str) -> dict[str, Any]:
        """The merged imports, without their records, and any whose run cannot be read."""
        return gather.list_imports(ctx, slug)

    @api.post("/projects/{slug}/imports")
    def create_import(slug: str, body: ImportIn) -> dict[str, Any]:
        """Import one export at ``gather.upload``; 422 with the reason when refused."""
        return gather.create_import(ctx, slug, body)

    return api
