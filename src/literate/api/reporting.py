"""The review's registration, funding and competing interests (H8-13, PRISMA 2020 items 24a,
25 and 26).

``GET /projects/{slug}/reporting`` gives the three details as ``project.yaml`` holds them;
``PUT /projects/{slug}/reporting`` replaces them (``null`` or blank text clears one) for a named
person, under the project's write lock. A refusal is 422.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from literate.api.context import ApiContext
from literate.core.models import Registration
from literate.core.reporting import ReportingError, record_reporting, reporting_details


class ReportingIn(BaseModel):
    """Body of ``PUT /reporting``: the three details, each ``null`` when there is none."""

    by: str
    registration: Registration | None = None
    funding: str | None = Field(default=None, max_length=2000)
    competing_interests: str | None = Field(default=None, max_length=2000)


def router(ctx: ApiContext) -> APIRouter:
    """The routes under ``/projects/{slug}/reporting``."""
    api = APIRouter()

    @api.get("/projects/{slug}/reporting")
    def get_reporting(slug: str) -> dict[str, Any]:
        """The registration, funding and competing interests on record."""
        with ctx.locked(slug):
            return reporting_details(ctx.store(slug).meta)

    @api.put("/projects/{slug}/reporting")
    def put_reporting(slug: str, body: ReportingIn) -> dict[str, Any]:
        """Record the three details for the person ``by``."""
        with ctx.writing(slug):
            try:
                meta = record_reporting(
                    ctx.store(slug),
                    registration=body.registration,
                    funding=body.funding,
                    competing_interests=body.competing_interests,
                    by=body.by,
                )
            except ReportingError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        return reporting_details(meta)

    return api
