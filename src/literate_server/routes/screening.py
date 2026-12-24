"""Route group H10-4d1 of ``docs/port/routes.md``: title and abstract screening (decisions,
confirmations, the screening guide, the blind check, overturns, re-screening, learning rounds and
screening notes).

Each handler wraps the function of :mod:`literate.api.screening`;
only the declaration (path, status, how the body is read) is Django's.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI, Status

from literate.api import screening as routes
from literate.api.context import ApiContext
from literate.api.projects import HumanAction, RunAgent
from literate.api.screening import (
    CheckAcceptance,
    Confirmations,
    Decisions,
    GuideAdoption,
    GuideIn,
    MissRateStart,
    ModelCheckIn,
    ScreeningNoteIn,
)
from literate_server.routes.config import may_use


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the group's routes to ``api``, over ``ctx``."""

    @api.post("/projects/{slug}/decisions")
    def decide(request: HttpRequest, slug: str, body: Decisions) -> dict[str, Any]:
        """Record a person's screening decisions, like ``literate decide``."""
        return routes.decide(ctx, slug, body)

    @api.post("/projects/{slug}/confirmations")
    def confirm(request: HttpRequest, slug: str, body: Confirmations) -> dict[str, Any]:
        """Confirm the agent's current decisions as the person's, like ``literate confirm``."""
        return routes.confirm(ctx, slug, body)

    # the literal paths under …/screening/guide/ come before …/guide/{version}, which Django
    # would otherwise match first (and answer 405 for their method)
    @api.post("/projects/{slug}/screening/guide/draft", response={202: dict[str, Any]})
    def draft_screening_guide(
        request: HttpRequest, slug: str, body: RunAgent
    ) -> Status[dict[str, Any]]:
        """The guide agent drafts a guide from the person's screening, as a job (H3-4b)."""
        return Status(202, routes.draft_screening_guide(ctx, slug, body))

    @api.post("/projects/{slug}/screening/guide/adopt")
    def adopt_screening_guide(
        request: HttpRequest, slug: str, body: GuideAdoption
    ) -> dict[str, Any]:
        """A person adopts an existing screening guide version (404 for a missing one)."""
        return routes.adopt_screening_guide(ctx, slug, body)

    @api.get("/projects/{slug}/screening/guide")
    def screening_guide(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The adopted screening guide (``null`` for none) and every version's number."""
        return routes.screening_guide(ctx, slug)

    @api.put("/projects/{slug}/screening/guide")
    def put_screening_guide(request: HttpRequest, slug: str, body: GuideIn) -> dict[str, Any]:
        """A person writes a screening guide; it is written as the next version and adopted."""
        return routes.put_screening_guide(ctx, slug, body)

    @api.get("/projects/{slug}/screening/guide/{version}")
    def screening_guide_version(request: HttpRequest, slug: str, version: int) -> dict[str, Any]:
        """One screening guide version and its YAML."""
        return routes.screening_guide_version(ctx, slug, version)

    @api.post("/projects/{slug}/screening/check/accept")
    def accept_blind_check(
        request: HttpRequest, slug: str, body: CheckAcceptance
    ) -> dict[str, Any]:
        """A person goes ahead after a failed blind check, with a reason the checklist reports."""
        return routes.accept_blind_check(ctx, slug, body)

    @api.post("/projects/{slug}/screening/miss-rate")
    def start_miss_rate(request: HttpRequest, slug: str, body: MissRateStart) -> dict[str, Any]:
        """A person starts a miss-rate check: a random sample of the agent's excludes (H13-9)."""
        return routes.start_miss_rate(ctx, slug, body)

    @api.get("/projects/{slug}/screening/overturns")
    def screening_overturns(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The person's overturns of the agent and what a re-screen would change (H3-7)."""
        return routes.screening_overturns(ctx, slug)

    @api.post("/projects/{slug}/screening/rescreen", response={202: dict[str, Any]})
    def rescreen_job(request: HttpRequest, slug: str, body: HumanAction) -> Status[dict[str, Any]]:
        """Re-screen the agent's own decisions made under an older guide, as a job (H3-7)."""
        return Status(202, routes.rescreen_job(ctx, slug, body))

    @api.get("/projects/{slug}/screening/rounds")
    def screening_rounds(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The learning rounds, the sample and the disagreements on labelled papers (H3-5b)."""
        return routes.screening_rounds(ctx, slug)

    @api.post("/projects/{slug}/screening/rounds", response={202: dict[str, Any]})
    def start_screening_round(
        request: HttpRequest, slug: str, body: RunAgent
    ) -> Status[dict[str, Any]]:
        """Start the next learning round as a job."""
        return Status(202, routes.start_screening_round(ctx, slug, body))

    @api.post("/projects/{slug}/screening/model-check", response={202: dict[str, Any]})
    def model_check_job(
        request: HttpRequest, slug: str, body: ModelCheckIn
    ) -> Status[dict[str, Any]]:
        """Check a model against the person's screening decisions, as a job (H13-6b); a model
        connection only by its owner, as an owner of the project."""
        may_use(request, body.connection)
        return Status(202, routes.model_check_job(ctx, slug, body))

    @api.get("/projects/{slug}/screening/model-check")
    def model_check_results(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The latest model checks, newest first (H13-6b)."""
        return routes.model_check_results(ctx, slug)

    @api.get("/projects/{slug}/screening/notes")
    def get_screening_notes(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The people's general screening notes, oldest first."""
        return routes.get_screening_notes(ctx, slug)

    @api.post("/projects/{slug}/screening/notes")
    def post_screening_note(
        request: HttpRequest, slug: str, body: ScreeningNoteIn
    ) -> dict[str, Any]:
        """A person adds a note on the screening as a whole."""
        return routes.post_screening_note(ctx, slug, body)
