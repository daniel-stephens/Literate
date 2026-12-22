"""Route group H10-4e of ``docs/port/routes.md``: a person's answers, their verification of the
agent's answers, and their notes on a paper.

Each handler wraps the function of :mod:`literate.api.answers` that the FastAPI app's route
wraps too; only the declaration (path, status, how the body is read) is Django's.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI

from literate.api import answers as routes
from literate.api.answers import Answers, Note, Verify
from literate.api.context import ApiContext


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the group's routes to ``api``, over ``ctx``."""

    @api.post("/projects/{slug}/answers")
    def answer(request: HttpRequest, slug: str, body: Answers) -> dict[str, Any]:
        """Record a person's own answers (quote-checked), like ``literate answer``."""
        return routes.answer(ctx, slug, body)

    @api.post("/projects/{slug}/answers/verify")
    def verify(request: HttpRequest, slug: str, body: Verify) -> dict[str, Any]:
        """Verify the agent's current answer as the person's, like ``literate answer --verify``."""
        return routes.verify(ctx, slug, body)

    @api.get("/projects/{slug}/notes/{paper}")
    def read_note(request: HttpRequest, slug: str, paper: str) -> dict[str, Any]:
        """The person's note for ``paper`` (``text`` is null when there is none)."""
        return routes.read_note(ctx, slug, paper)

    @api.put("/projects/{slug}/notes/{paper}")
    def note(request: HttpRequest, slug: str, paper: str, body: Note) -> dict[str, Any]:
        """Write the person's note for ``paper``, like ``literate note``."""
        return routes.write_note(ctx, slug, paper, body)
