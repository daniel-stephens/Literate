"""Independent blind screening endpoints (H8-4): the per-phase agreement report with its
disagreements, and adjudications.

``GET /projects/{slug}/dual`` reports each screening checkpoint the project uses
(:func:`~literate.core.dual.phase_report`). It names a disagreement's agent verdict only for a
paper the person has already decided blind, so it never shows a hidden verdict.
``POST /projects/{slug}/dual/adjudications`` records a person's adjudication; the adjudicator may
be a second named person. Writes hold the project's write lock and are refused while a job runs;
refusals are 409 (the checkpoint) or 422 (the input) through the app's handlers.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from literate.api.context import ApiContext
from literate.core.decisions import FILTER, FULLTEXT
from literate.core.dual import adjudicate, is_dual, phase_report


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


def router(ctx: ApiContext) -> APIRouter:
    """The independent screening routes under ``/projects/{slug}/dual``."""
    api = APIRouter()

    @api.get("/projects/{slug}/dual")
    def dual_state(slug: str) -> dict[str, Any]:
        """Whether the review screens with two reviewers, and each screening phase's report."""
        with ctx.locked(slug):
            store = ctx.store(slug)
            used = store.settings.checkpoints
            phases = [
                phase_report(store, s).model_dump(mode="json")
                for s in (FILTER, FULLTEXT)
                if s in used
            ]
            return {"dual": is_dual(store), "phases": phases}

    @api.post("/projects/{slug}/dual/adjudications")
    def record_adjudication(slug: str, body: Adjudication) -> dict[str, Any]:
        """Record a person's adjudication of a disagreement at ``stage``."""
        with ctx.writing(slug):
            record = adjudicate(
                ctx.store(slug),
                body.stage,
                body.paper,
                body.decision,
                body.criterion,
                body.reason,
                body.by,
                note=body.note,
            )
        return {"adjudication": record.model_dump(mode="json")}

    return api
