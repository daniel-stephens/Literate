"""Route group H10-4d2 of ``docs/port/routes.md``, full text: the state and counts, the agent's
run, decisions, confirmations, retrievals and study links.

Each handler wraps the function of :mod:`literate.api.fulltext`;
only the declaration (path, status, how the body is read) is Django's.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI, Status

from literate.api import fulltext as routes
from literate.api.context import ApiContext
from literate.api.fulltext import (
    FulltextConfirmations,
    FulltextDecision,
    RetrievalIn,
    RunFulltext,
    StudyLink,
    StudyUnlink,
)


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the full-text routes to ``api``, over ``ctx``."""

    @api.get("/projects/{slug}/fulltext")
    def fulltext_state(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Each sought report's retrieval state, study and decisions, and the PRISMA counts."""
        return routes.state(ctx, slug)

    @api.post("/projects/{slug}/fulltext/run", response={202: dict[str, Any]})
    def run_job(request: HttpRequest, slug: str, body: RunFulltext) -> Status[dict[str, Any]]:
        """Start the full-text agent as a background job."""
        return Status(202, routes.start_run(ctx, slug, body))

    @api.post("/projects/{slug}/fulltext/decisions")
    def decide(request: HttpRequest, slug: str, body: FulltextDecision) -> dict[str, Any]:
        """Record a person's full-text decision; an exclusion names exactly one reason."""
        return routes.record_decision(ctx, slug, body)

    @api.post("/projects/{slug}/fulltext/confirmations")
    def confirm(request: HttpRequest, slug: str, body: FulltextConfirmations) -> dict[str, Any]:
        """Confirm the agent's current full-text decisions as the person's."""
        return routes.confirm_decisions(ctx, slug, body)

    @api.post("/projects/{slug}/fulltext/retrievals")
    def retrieval(request: HttpRequest, slug: str, body: RetrievalIn) -> dict[str, Any]:
        """Mark a sought report not retrieved (or retrieved after all), with a reason."""
        return routes.mark_retrieval(ctx, slug, body)

    @api.post("/projects/{slug}/fulltext/studies")
    def link(request: HttpRequest, slug: str, body: StudyLink) -> dict[str, Any]:
        """Link reports of one study; they count as one study."""
        return routes.link_study(ctx, slug, body)

    @api.post("/projects/{slug}/fulltext/studies/unlink")
    def unlink(request: HttpRequest, slug: str, body: StudyUnlink) -> dict[str, Any]:
        """Take reports out of the studies they are linked in."""
        return routes.unlink_study(ctx, slug, body)
