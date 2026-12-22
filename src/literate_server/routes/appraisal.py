"""Route group H10-4f of ``docs/port/routes.md``: appraisal (the view, the agent's run, and a
person's confirmations, overrides and design corrections).

Each handler wraps the function of :mod:`literate.api.appraisal` that the FastAPI app's route
wraps too; only the declaration (path, status, how the body is read) is Django's.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI, Status

from literate.api import appraisal as routes
from literate.api.appraisal import (
    ConfirmItem,
    ConfirmStudy,
    CorrectDesign,
    OverrideItem,
    RunAppraisal,
)
from literate.api.context import ApiContext


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the appraisal routes to ``api``, over ``ctx``."""

    @api.get("/projects/{slug}/appraisal")
    def appraisal_view(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The tool and every included study with its design and current judgements."""
        return routes.view(ctx, slug)

    @api.post("/projects/{slug}/appraisal/run", response={202: dict[str, Any]})
    def run_job(request: HttpRequest, slug: str, body: RunAppraisal) -> Status[dict[str, Any]]:
        """Start the appraisal agent as a background job (checked under the write lock)."""
        return Status(202, routes.start_run(ctx, slug, body))

    @api.post("/projects/{slug}/appraisal/confirm")
    def confirm_item(request: HttpRequest, slug: str, body: ConfirmItem) -> dict[str, Any]:
        """A person confirms the agent's current judgement of one item."""
        return routes.confirm_judgement(ctx, slug, body)

    @api.post("/projects/{slug}/appraisal/confirm-study")
    def confirm_all(request: HttpRequest, slug: str, body: ConfirmStudy) -> dict[str, Any]:
        """A person confirms every judgement of a study; not-found quotes are left for them."""
        return routes.confirm_whole_study(ctx, slug, body)

    @api.post("/projects/{slug}/appraisal/override")
    def override_item(request: HttpRequest, slug: str, body: OverrideItem) -> dict[str, Any]:
        """A person's own judgement of one item, with a reason (and its quote, checked)."""
        return routes.override_judgement(ctx, slug, body)

    @api.post("/projects/{slug}/appraisal/design")
    def design_item(request: HttpRequest, slug: str, body: CorrectDesign) -> dict[str, Any]:
        """A person corrects an included study's design, with a reason."""
        return routes.correct_study_design(ctx, slug, body)
