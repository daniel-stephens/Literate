"""Route group H10-4d2 of ``docs/port/routes.md``, dual screening: the per-phase agreement
report and adjudications.

Each handler wraps the function of :mod:`literate.api.dual` that the FastAPI app's route wraps
too; only the declaration (path, how the body is read) is Django's.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI

from literate.api import dual as routes
from literate.api.context import ApiContext
from literate.api.dual import Adjudication


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the dual screening routes to ``api``, over ``ctx``."""

    @api.get("/projects/{slug}/dual")
    def dual_state(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Whether the review screens with two reviewers, and each screening phase's report."""
        return routes.state(ctx, slug)

    @api.post("/projects/{slug}/dual/adjudications")
    def record_adjudication(request: HttpRequest, slug: str, body: Adjudication) -> dict[str, Any]:
        """Record a person's adjudication of a disagreement at ``stage``."""
        return routes.record(ctx, slug, body)
