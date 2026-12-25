"""Project members and roles (H12-2, SPEC §3.10 "Accounts"): a person sees and changes only the
projects they belong to.

The check is in one place, :class:`Member`, the API's default auth (after
:class:`~literate_server.auth.LoggedIn`'s session and CSRF checks): on any route under
``/projects/{slug}`` it reads the caller's role in that project into ``request.role`` and refuses
what the role may not do:

- not a member (or no such project): 404, as for a missing project, so a project's existence is
  not revealed;
- ``read-only``: reads only (GET, HEAD, OPTIONS; the event stream is a GET);
- ``reviewer``: also writes, but not the :data:`OWNER_ONLY` routes (deleting the project, managing
  its members);
- ``owner``: everything.

A Django superuser (``adduser --admin``) is treated as an owner of every project. Memberships live
only on the server (``store.Membership``); the CLI and the folder store have none.

An open event stream re-checks the session and the membership every :data:`RECHECK_SECONDS`
(:class:`StreamGuard`) and ends when either is gone.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from importlib import import_module
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import auth as django_auth
from django.contrib.sessions.backends.base import SessionBase
from django.db import connection
from django.http import HttpRequest
from ninja.errors import HttpError

from literate.core.paths import validate_slug
from literate.core.store import ProjectNotFoundError
from literate_server.auth import LoggedIn
from literate_server.store.models import ROLES, Membership, Project

log = logging.getLogger(__name__)

OWNER = "owner"
REVIEWER = "reviewer"
READ_ONLY = "read-only"

READS = frozenset({"GET", "HEAD", "OPTIONS"})
"""Methods a ``read-only`` member may use."""

OWNER_ONLY: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DELETE", re.compile(r"^/projects/\{slug\}$")),
    ("*", re.compile(r"^/projects/\{slug\}/members(/.*)?$")),
)
"""Writes only an owner may make: deleting the project and managing its members (routes H12-2b
adds), as (method or ``*`` for any write, path pattern of the route)."""

NO_PROJECT = "no project {slug!r}"
"""The 404 of a non-member: the Postgres store's own words for a missing project."""
READ_ONLY_REFUSED = "You can read this project but not change it (your role is read-only)"
OWNER_REFUSED = "Only the project's owner can do this"
LAST_OWNER = (
    "A project needs at least one owner: make someone else an owner before removing or"
    " changing this one"
)

RECHECK_SECONDS = 15.0
"""How often an open event stream re-checks the session and the membership (at most 30 s)."""

PROJECT_ROUTE = re.compile(r"^/projects/\{slug\}(/|$)")
"""The routes :class:`Member` checks: a project's own."""

_PARAMETER = re.compile(r"<(?:[^:>]+:)?([^>]+)>")


def role_of(user: Any, slug: str) -> str | None:
    """``user``'s role in project ``slug``: ``owner`` for a superuser, else the membership's role,
    else ``None`` (not a member, no such project, or an inactive user)."""
    if user is None or not getattr(user, "is_active", False):
        return None
    if getattr(user, "is_superuser", False):
        return OWNER
    found = Membership.objects.filter(project__slug=slug, user=user).values_list("role", flat=True)
    return next(iter(found), None)


def visible(user: Any, slugs: list[str]) -> list[str]:
    """The slugs of ``slugs`` that ``user`` may see, in the same order."""
    if getattr(user, "is_superuser", False):
        return slugs
    mine = set(
        Membership.objects.filter(user=user, project__slug__in=slugs).values_list(
            "project__slug", flat=True
        )
    )
    return [slug for slug in slugs if slug in mine]


def add_member(slug: str, user: Any, role: str) -> Membership:
    """Give ``user`` ``role`` in project ``slug`` (replacing a role they had);
    :class:`~literate.core.store.ProjectNotFoundError` when there is no such project."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}: one of {', '.join(ROLES)}")
    try:
        project = Project.objects.get(slug=slug)
    except Project.DoesNotExist as exc:
        raise ProjectNotFoundError(NO_PROJECT.format(slug=slug)) from exc
    member, _ = Membership.objects.update_or_create(
        project=project, user=user, defaults={"role": role}
    )
    return member


def leaves_no_owner(slug: str, username: str) -> bool:
    """Whether ``username`` is an owner of ``slug`` and no other owner has an active account (an
    owner who cannot log in does not count): removing or demoting them would leave none. Locks the
    owners' membership rows and their accounts (call it in a transaction), so two owners stepping
    down or being deactivated at once cannot both pass.
    Used by the members routes (409) and the admin (a form error)."""
    rows = (
        Membership.objects.select_related("user")
        .select_for_update(of=("self", "user"))  # the accounts too: deactivating one changes it
        .filter(project__slug=slug, role=OWNER)
    )
    owners = [(row.user.get_username(), row.user.is_active) for row in rows]
    return username in {name for name, _ in owners} and not any(
        active for name, active in owners if name != username
    )


def only_owner_of(username: str) -> list[str]:
    """The projects ``username`` is the last active owner of, by slug: deleting or deactivating
    the account would leave each with no owner who can log in (#577). Locks the owners' rows
    (call it in a transaction), as :func:`leaves_no_owner` does."""
    owned = (
        Membership.objects.filter(user__username=username, role=OWNER)
        .order_by("project__slug")
        .values_list("project__slug", flat=True)
    )
    return [slug for slug in owned if leaves_no_owner(slug, username)]


def route_of(request: HttpRequest) -> str:
    """The route's path as the API declares it (``/projects/{slug}/…``), from Django's match."""
    match = request.resolver_match
    route = match.route if match is not None else request.path
    route = _PARAMETER.sub(r"{\1}", route)
    return "/" + route.split("api/", 1)[-1].lstrip("/") if "api/" in route else route


def allowed(role: str | None, method: str, route: str) -> int | None:
    """``None`` when ``role`` may use ``method route``; else the status that refuses it."""
    if role is None:
        return 404
    if method in READS:
        return None
    if role == READ_ONLY:
        return 403
    owner_only = any(m in ("*", method) and p.match(route) for m, p in OWNER_ONLY)
    if owner_only and role != OWNER:
        return 403
    return None


class Member(LoggedIn):
    """The API's default auth: a logged-in session (:class:`LoggedIn`), then on a project's
    routes the caller's role, in ``request.role``, checked against what the route does."""

    def __call__(self, request: HttpRequest) -> Any:
        """The user, or :class:`~literate.core.store.ProjectNotFoundError` (404) for a non-member,
        or 403 for a write their role may not make."""
        user = super().__call__(request)
        match = request.resolver_match
        route = route_of(request)
        if match is None or not PROJECT_ROUTE.match(route):
            return user
        slug = match.kwargs["slug"]
        validate_slug(slug)  # 422 for a name that cannot be a project, as before (no lookup)
        role = role_of(user, slug)
        refused = allowed(role, request.method or "GET", route)
        if refused == 404:
            raise ProjectNotFoundError(NO_PROJECT.format(slug=slug))
        if refused == 403:
            raise HttpError(403, READ_ONLY_REFUSED if role == READ_ONLY else OWNER_REFUSED)
        request.role = role  # type: ignore[attr-defined]
        return user


def still_allowed(session_key: str | None, slug: str) -> bool:
    """Whether the session ``session_key`` is still logged in (not logged out, not expired, its
    user active with the same password) and its user still a member of ``slug``."""
    if not session_key:
        return False
    engine = import_module(settings.SESSION_ENGINE)
    session: SessionBase = engine.SessionStore(session_key)
    holder = HttpRequest()
    holder.session = session
    user = django_auth.get_user(holder)  # anonymous when the session is gone
    if not user.is_authenticated:
        return False
    return role_of(user, slug) is not None  # get_user read the user afresh


class StreamGuard:
    """Ends an open event stream once its session or its membership is gone: called by the stream
    between polls, it re-checks (:func:`still_allowed`) when :data:`RECHECK_SECONDS` have passed on
    ``clock`` since the last check, on the request's own thread, closing its connection after."""

    def __init__(
        self, request: HttpRequest, slug: str, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._key = request.session.session_key if hasattr(request, "session") else None
        self._slug = slug
        self._clock = clock
        self._checked = clock()

    async def __call__(self) -> bool:
        """``False`` once the stream must end."""
        now = self._clock()
        if now - self._checked < RECHECK_SECONDS:
            return True
        self._checked = now
        ok: bool = await sync_to_async(self._check, thread_sensitive=True)()
        if not ok:
            log.info("event stream of %s ended: session or membership gone", self._slug)
        return ok

    def _check(self) -> bool:
        try:
            return still_allowed(self._key, self._slug)
        finally:
            connection.close()
