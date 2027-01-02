"""Route group H10-4h of ``docs/port/routes.md``: what the server can run with, the LLM
connection check, a review's own configuration, and a run's cost estimate (H13-5).

Each handler wraps the function of :mod:`literate.api.config`;
only the declaration (path, status, how the body is read) is Django's. The LLM check calls the
provider and waits for it (up to its time limit); as a sync view it runs on the request's own
thread, never on the event loop. The database connection check went with the connectors (#974).
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI
from ninja.errors import HttpError

from literate.api import config as routes
from literate.api.config import ConfigIn, LlmCheckIn
from literate.api.context import ApiContext
from literate.core.review_config import ReviewConfigError, load_config
from literate_server.connections.address import AddressError, check_address
from literate_server.connections.models import ModelConnection
from literate_server.members import OWNER, OWNER_REFUSED

NOT_YOURS = "You can choose only one of your own model connections: no connection {id} of yours"


def may_name(
    request: HttpRequest,
    ctx: ApiContext,
    slug: str,
    connection: int | None,
    task: str | None = None,
) -> None:
    """Refuse a config that newly names a model connection unless the caller is an owner of the
    project and the connection is theirs (``decisions/608.md``); keeping the one already named is
    open to anyone who may change the config."""
    if connection is None:
        return
    try:
        config = load_config(ctx.store(slug))
        # only the same slot unchanged is a keep: moving a named connection to another slot is
        # naming it anew (#1059 R1-2)
        slots: dict[str, int] = {str(k): v for k, v in config.tasks.items()}
        kept = config.connection if task is None else slots.get(task)
        if connection == kept:
            return
    except ReviewConfigError:
        pass  # an unreadable config.yaml is being replaced: check the connection as new
    may_use(request, connection)


def may_use(request: HttpRequest, connection: int | None) -> None:
    """Refuse a model connection unless the caller is an owner of the project (403) and it is
    theirs (422): naming it in the config, or checking it against the screening (H13-6b)."""
    if connection is None:
        return
    if getattr(request, "role", None) != OWNER:
        raise HttpError(403, OWNER_REFUSED)
    if not ModelConnection.objects.filter(pk=connection, owner=request.user).exists():
        raise HttpError(422, NOT_YOURS.format(id=connection))


def may_call(url: str | None) -> None:
    """Refuse (422) an address the server may not call (``connections.address``): a review's
    ``local`` address or one an LLM check is aimed at (H13-6a2)."""
    if not url:
        return
    try:
        check_address(url.strip())
    except AddressError as exc:
        raise HttpError(422, str(exc)) from None


def _new_base_url(ctx: ApiContext, slug: str, base_url: str | None) -> str | None:
    """``base_url`` when it differs from the saved one (a saved one is checked when a run starts,
    so an old address does not block saving the budget)."""
    try:
        saved = load_config(ctx.store(slug)).base_url
    except ReviewConfigError:
        return base_url
    return None if base_url and saved == base_url.strip().rstrip("/") else base_url


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the configuration routes to ``api``, over ``ctx``."""

    @api.get("/config")
    def config(request: HttpRequest) -> dict[str, Any]:
        """What this server can run with: runtimes, models and budget (no secrets)."""
        return routes.server_config()

    @api.post("/config/llm/check")
    def check_llm_route(request: HttpRequest, body: LlmCheckIn) -> dict[str, Any]:
        """Ask an LLM provider for its models: is the connection active, is the model there.
        An address the server may not call is refused (422) before any call."""
        may_call(body.base_url)
        return routes.llm_check(body)

    @api.get("/projects/{slug}/config")
    def review_config(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The review's runtime, model and budget (``null`` is the server's default)."""
        return routes.review_config(ctx, slug)

    @api.get("/projects/{slug}/cost-estimate")
    def cost_estimate(
        request: HttpRequest, slug: str, run: str, size: int | None = None
    ) -> dict[str, Any]:
        """What the agent run ``run`` (of ``size``, for one that takes it) would cost, the
        budget, spent, left and whether it fits."""
        return routes.cost_estimate(ctx, slug, run, size)

    @api.put("/projects/{slug}/config")
    def set_review_config(request: HttpRequest, slug: str, body: ConfigIn) -> dict[str, Any]:
        """Replace the review's runtime, model, model connection and budget; recorded
        as an event. Only an owner may name a connection, and only their own."""
        may_name(request, ctx, slug, body.connection)
        for task, connection in (body.tasks or {}).items():  # each task's own (#1057)
            may_name(request, ctx, slug, connection, task)
        may_call(_new_base_url(ctx, slug, body.base_url))
        return routes.set_review_config(ctx, slug, body)
