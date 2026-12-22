"""The review's registration, funding and competing interests (H8-13, PRISMA 2020 items 24a,
25 and 26).

``GET /projects/{slug}/reporting`` gives the three details as ``project.yaml`` holds them;
``PUT /projects/{slug}/reporting`` replaces them (``null`` or blank text clears one) for a named
person, under the project's write lock. A refusal is 422.

Route group H10-4g of ``docs/port/routes.md``: the functions here hold the routes' logic for both
servers; :func:`router` declares them for the FastAPI app and ``literate_server.routes.reports``
for the Django server. Nothing at module level imports a web framework.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from literate.api.context import ApiContext, InputError
from literate.core.models import Registration
from literate.core.reporting import ReportingError, record_reporting, reporting_details

if TYPE_CHECKING:
    from fastapi import APIRouter


class ReportingIn(BaseModel):
    """Body of ``PUT /reporting``: the three details, each ``null`` when there is none."""

    by: str
    registration: Registration | None = None
    funding: str | None = Field(default=None, max_length=2000)
    competing_interests: str | None = Field(default=None, max_length=2000)


def get_reporting(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /reporting``: the registration, funding and competing interests on record."""
    with ctx.locked(slug):
        return reporting_details(ctx.store(slug).meta)


def put_reporting(ctx: ApiContext, slug: str, body: ReportingIn) -> dict[str, Any]:
    """``PUT /reporting``: record the three details for the person ``by``."""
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
            raise InputError(str(exc)) from exc
    return reporting_details(meta)


def router(ctx: ApiContext) -> APIRouter:
    """The routes under ``/projects/{slug}/reporting``, for the FastAPI app (imported here so the
    module itself needs no web framework; removed in H10-6)."""
    from fastapi import APIRouter

    from literate.api import reporting as routes  # the module's functions, by their names

    api = APIRouter()

    @api.get("/projects/{slug}/reporting")
    def get_reporting(slug: str) -> dict[str, Any]:
        """The registration, funding and competing interests on record."""
        return routes.get_reporting(ctx, slug)

    @api.put("/projects/{slug}/reporting")
    def put_reporting(slug: str, body: ReportingIn) -> dict[str, Any]:
        """Record the three details for the person ``by``."""
        return routes.put_reporting(ctx, slug, body)

    return api
