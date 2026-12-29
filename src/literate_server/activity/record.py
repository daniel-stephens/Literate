"""Writing, reading and pruning the ``activity`` table (H12-4b).

:class:`RecordWrites` is the one middleware that records requests: every write (POST, PUT, PATCH,
DELETE) under ``/api``, the log-ins and log-outs among them. It reads only the request's method,
route, session user and client address and the response's status, never a body.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

from literate_server import ratelimit
from literate_server.activity.models import Activity

log = logging.getLogger(__name__)

clock: Callable[[], datetime] = timezone.now
"""The time now; the tests put in a fake clock."""

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOGIN_ROUTE = "/auth/login"
LOGOUT_ROUTE = "/auth/logout"
PASSWORD_ROUTE = "/auth/password"
LOGIN_ATTEMPT = "literate_login_attempt"
"""The request attribute where the log-in route leaves the username it was given (never the
password), so a failure can name an account that exists."""


def record(
    kind: str,
    *,
    username: str = "",
    address: str = "",
    project: str = "",
    method: str = "",
    route: str = "",
    status: int | None = None,
) -> None:
    """Append one row; a database error is logged, never raised, so recording cannot break the
    request or the command it records."""
    try:
        Activity.objects.create(
            at=clock(),
            username=username[:150],
            address=address[:150],
            kind=kind,
            project=project[:200],
            method=method,
            route=route[:300],
            status=status,
        )
    except DatabaseError as exc:
        log.error("activity: could not record %s by %r: %s", kind, username or "-", exc)


def _kind(route: str, status: int) -> str:
    if route == LOGIN_ROUTE:
        return "login" if status < 400 else "login-refused" if status == 429 else "login-failed"
    if route == LOGOUT_ROUTE:
        return "logout"
    if route == PASSWORD_ROUTE:
        return "password-changed" if status < 400 else "password-refused"
    return "write"


def known_username(username: object) -> str:
    """``username`` when an account of that name exists, else blank: a name typed by mistake (or
    a password typed into the name field) is not kept."""
    if not isinstance(username, str) or not username:
        return ""
    try:
        known = get_user_model().objects.filter(username=username).exists()
    except DatabaseError as exc:  # the request still answers; the row is kept without the name
        log.error("activity: could not look up a log-in's username: %s", exc)
        return ""
    return username if known else ""


class RecordWrites:
    """Record every write request under ``/api`` after its response (H12-4b)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """The view's response, recorded when the request is a write under ``/api``."""
        if request.method not in WRITES or not request.path.startswith("/api/"):
            return self.get_response(request)
        from literate_server.members import route_of  # imports the store's models

        user = getattr(request, "user", None)
        before = user.get_username() if user is not None and user.is_authenticated else ""
        status = 500
        try:
            response = self.get_response(request)
            status = response.status_code
            return response
        finally:
            route = route_of(request)
            after = getattr(request, "user", None)
            username = before or (
                after.get_username() if after is not None and after.is_authenticated else ""
            )
            kind = _kind(route, status)
            if not username and kind.startswith("login"):
                username = known_username(getattr(request, LOGIN_ATTEMPT, ""))
            match = request.resolver_match
            slug = match.kwargs.get("slug", "") if match is not None else ""
            record(
                kind,
                username=username,
                address=ratelimit.client_address(request),
                project=slug if isinstance(slug, str) else "",
                method=request.method or "",
                route=route,
                status=status,
            )


def rows(
    *,
    username: str | None = None,
    project: str | None = None,
    since: datetime | None = None,
    limit: int = 100,
) -> list[Activity]:
    """The newest ``limit`` rows, newest first, filtered by username, project and time."""
    found = Activity.objects.all()
    if username is not None:
        found = found.filter(username=username)
    if project is not None:
        found = found.filter(project=project)
    if since is not None:
        found = found.filter(at__gte=since)
    return list(found.order_by("-at", "-id")[:limit])


def prune(days: int | None = None) -> int:
    """Delete the rows older than ``days`` (default: the ``LITERATE_ACTIVITY_DAYS`` setting);
    the number deleted."""
    keep = settings.LITERATE_ACTIVITY_DAYS if days is None else days
    old = Activity.objects.filter(at__lt=clock() - timedelta(days=keep))
    deleted, _ = QuerySet.delete(old)  # the one delete ActivityQuerySet lets through
    return int(deleted)
