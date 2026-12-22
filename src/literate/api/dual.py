"""Independent blind screening endpoints (H8-4): the per-phase agreement report with its
disagreements, and adjudications.

``GET /projects/{slug}/dual`` reports each screening checkpoint the project uses
(:func:`~literate.core.dual.phase_report`). It names a disagreement's agent verdict only for a
paper the person has already decided blind, so it never shows a hidden verdict.
``POST /projects/{slug}/dual/adjudications`` records a person's adjudication; the adjudicator may
be a second named person. Writes hold the project's write lock and are refused while a job runs;
refusals are 409 (the checkpoint) or 422 (the input) through the servers' handlers.

Route group H10-4d2 of ``docs/port/routes.md``: the functions here hold the routes' logic for both
servers; :func:`router` declares them for the FastAPI app and ``literate_server.routes.dual`` for
the Django server. Nothing at module level imports a web framework.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from literate.api.context import ApiContext
from literate.core.decisions import FILTER, FULLTEXT
from literate.core.dual import adjudicate, is_dual, phase_report

if TYPE_CHECKING:
    from fastapi import APIRouter


class Adjudication(BaseModel):
    """Body of ``POST /dual/adjudications``: one person's adjudication of one disagreement."""

    by: str
    stage: Literal["filter", "filter.fulltext"] = "filter"
    paper: str
    decision: str
    criterion: str = "manual"
    """Protocol criterion ids joined by commas, or ``manual``; at full text an exclusion names
    exactly one id, or ``other``."""
    reason: str
    note: str | None = None


def state(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /dual``: whether the review screens with two reviewers, and each screening phase's
    report."""
    with ctx.locked(slug):
        store = ctx.store(slug)
        used = store.settings.checkpoints
        phases = [
            phase_report(store, s).model_dump(mode="json") for s in (FILTER, FULLTEXT) if s in used
        ]
        return {"dual": is_dual(store), "phases": phases}


def record(ctx: ApiContext, slug: str, body: Adjudication) -> dict[str, Any]:
    """``POST /dual/adjudications``: record a person's adjudication of a disagreement at
    ``stage``."""
    with ctx.writing(slug):
        adjudication = adjudicate(
            ctx.store(slug),
            body.stage,
            body.paper,
            body.decision,
            body.criterion,
            body.reason,
            body.by,
            note=body.note,
        )
    return {"adjudication": adjudication.model_dump(mode="json")}


def router(ctx: ApiContext) -> APIRouter:
    """The independent screening routes under ``/projects/{slug}/dual``, for the FastAPI app
    (imported here so the module itself needs no web framework; removed in H10-6)."""
    from fastapi import APIRouter

    api = APIRouter()

    @api.get("/projects/{slug}/dual")
    def dual_state(slug: str) -> dict[str, Any]:
        """Whether the review screens with two reviewers, and each screening phase's report."""
        return state(ctx, slug)

    @api.post("/projects/{slug}/dual/adjudications")
    def record_adjudication(slug: str, body: Adjudication) -> dict[str, Any]:
        """Record a person's adjudication of a disagreement at ``stage``."""
        return record(ctx, slug, body)

    return api
