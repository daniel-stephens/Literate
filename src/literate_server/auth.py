"""Logins (H12-1, SPEC §3.10 "Accounts"): every API route behind a Django session.

:class:`LoggedIn` is the API's default auth (:func:`literate_server.api.create_api`): a request
without a logged-in session answers 401 ``{"detail": "Not logged in"}``, and a write (any method
but GET, HEAD, OPTIONS, TRACE) from a logged-in session also needs the CSRF token, sent back as the
``X-CSRFToken`` header from the ``csrftoken`` cookie, else 403. Only ``/api/health`` and
``POST /api/auth/login`` are open (its wrong passwords are limited:
:mod:`literate_server.ratelimit`); ``GET /api/auth/me`` runs without a session so it can set the
CSRF cookie the log-in form needs, and answers 401 itself when nobody is logged in.

Users are created by an admin (``python -m literate_server adduser`` or ``createsuperuser``); there
is no sign-up. A person changes their own password with ``POST /api/auth/password`` (#994). The
``by`` of a write is the session's user (:mod:`literate_server.actor`).
"""

from __future__ import annotations

from typing import Any

from django.contrib import auth
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import HttpRequest, JsonResponse
from django.middleware.csrf import get_token
from ninja import NinjaAPI, Schema, Status
from ninja.errors import AuthenticationError, HttpError
from ninja.security import SessionAuth
from ninja.utils import check_csrf

from literate_server import ratelimit
from literate_server.activity.record import LOGIN_ATTEMPT

NOT_LOGGED_IN = "Not logged in"
CSRF_FAILED = "The page's security token is missing or stale: reload the page and try again"
WRONG_LOGIN = "Wrong username or password"
WRONG_CURRENT = "That is not your current password"
SAME_PASSWORD = "The new password is the same as the current one"


class NotLoggedInError(AuthenticationError):
    """No logged-in session: 401 ``{"detail": "Not logged in"}``."""

    def __init__(self) -> None:
        super().__init__(401, NOT_LOGGED_IN)


class LoggedIn(SessionAuth):
    """A logged-in session, checked before the CSRF token, so a request without a session always
    answers 401 (never 403), whatever its method."""

    def __call__(self, request: HttpRequest) -> Any:
        """The logged-in user; :class:`NotLoggedInError` without one; 403 for a write without the
        CSRF token."""
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            raise NotLoggedInError()
        _require_csrf(request)
        return user


def _require_csrf(request: HttpRequest) -> None:
    if check_csrf(request) is not None:  # passes GET, HEAD, OPTIONS and TRACE
        raise HttpError(403, CSRF_FAILED)


class Credentials(Schema):
    """What the log-in form sends."""

    username: str
    password: str


class PasswordChange(Schema):
    """What the change-password dialog sends."""

    current: str
    new: str


def _account(request: HttpRequest) -> dict[str, Any]:
    user = request.user
    return {"username": user.get_username(), "admin": bool(getattr(user, "is_superuser", False))}


def register(api: NinjaAPI) -> None:
    """Add ``/auth/login``, ``/auth/logout``, ``/auth/password`` and ``/auth/me`` to ``api``."""

    @api.post("/auth/login", auth=None, response={200: dict[str, Any]})
    def login(request: HttpRequest, body: Credentials) -> dict[str, Any] | JsonResponse:
        """Start a session for a right username and password; 401 and no session otherwise. The
        CSRF token is required here too (from ``GET /auth/me``), so another site cannot log a
        browser in to an account of its choosing. Django gives the session a new key and the
        CSRF cookie a new token on log-in. Over the limit of wrong passwords for the username or
        the client's address: 429 with ``Retry-After``, whatever the password."""
        setattr(request, LOGIN_ATTEMPT, body.username)  # recorded only if the account exists
        _require_csrf(request)
        address = ratelimit.client_address(request)
        wait = ratelimit.retry_after(body.username, address)
        if wait is not None:
            return JsonResponse(
                {"detail": ratelimit.too_many(wait)}, status=429, headers={"Retry-After": str(wait)}
            )
        user = auth.authenticate(request, username=body.username, password=body.password)
        if user is None:
            ratelimit.record_failure(body.username, address)
            raise HttpError(401, WRONG_LOGIN)
        ratelimit.clear(body.username, address)
        auth.login(request, user)
        return _account(request)

    @api.post("/auth/logout", response={200: dict[str, Any]})
    def logout(request: HttpRequest) -> dict[str, Any]:
        """End the session (its row is deleted, the cookie cleared)."""
        auth.logout(request)
        return {}

    @api.post("/auth/password", response={200: dict[str, Any]})
    def change_password(
        request: HttpRequest, body: PasswordChange
    ) -> dict[str, Any] | JsonResponse:
        """Set the caller's own password (#994): 400 with the reason, and nothing changed, when the
        current one is wrong, or the new one is the same or fails Django's validators. A wrong
        current password counts toward the log-in limits, and over them the answer is 429 with
        ``Retry-After``. This session goes on; the person's other sessions are no longer logged in,
        as each holds a hash of the old password."""
        user = request.user
        if not user.is_authenticated:  # LoggedIn has refused this already; for the type checker
            raise NotLoggedInError()
        username, address = user.get_username(), ratelimit.client_address(request)
        wait = ratelimit.retry_after(username, address)
        if wait is not None:
            return JsonResponse(
                {"detail": ratelimit.too_many(wait, "wrong passwords")},
                status=429,
                headers={"Retry-After": str(wait)},
            )
        if not user.check_password(body.current):
            ratelimit.record_failure(username, address)
            raise HttpError(400, WRONG_CURRENT)
        ratelimit.clear(username, address)
        if body.new == body.current:
            raise HttpError(400, SAME_PASSWORD)
        try:
            validate_password(body.new, user)
        except ValidationError as exc:
            raise HttpError(400, " ".join(exc.messages)) from None
        user.set_password(body.new)
        user.save(update_fields=["password"])
        auth.update_session_auth_hash(request, user)
        return {}

    @api.get("/auth/me", auth=None, response={200: dict[str, Any], 401: dict[str, str]})
    def me(request: HttpRequest) -> Status[dict[str, Any]]:
        """Who is logged in, or 401; either way the response sets the CSRF cookie."""
        get_token(request)
        if not request.user.is_authenticated:
            return Status(401, {"detail": NOT_LOGGED_IN})
        return Status(200, _account(request))
