"""Log-in limits (H12-4a, SPEC §7 H12-4): wrong passwords are counted three ways, and over any
limit ``POST /api/auth/login`` answers 429 with ``Retry-After``, even for the right password,
until the window has passed:

- per **username and client address** (``LITERATE_LOGIN_MAX_FAILURES``, 5): the everyday limit.
  Guesses from one address do not lock the person out at another (#546);
- per **username** across every address (``LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME``, 20): many
  addresses cannot each take their five tries at one account without limit;
- per **client address**, any username (``LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS``, 20).

The count is rows of :class:`~literate_server.accounts.models.LoginFailure` in Postgres, so every
web process sees the same count. A successful log-in clears the failures of its username at its
address, not the username's total nor the address's, which run out with the window. The limits
come from the settings (``LITERATE_LOGIN_*``, :mod:`literate_server.config`). A wrong current
password in ``POST /api/auth/password`` counts the same way (#994). An account is never
locked: a refused attempt is not counted, so the window ends on its own.
"""

from __future__ import annotations

import ipaddress
import math
from collections.abc import Callable
from datetime import datetime, timedelta

from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from literate_server.accounts.models import LoginFailure

clock: Callable[[], datetime] = timezone.now
"""The time now; the tests put in a fake clock."""

KEY_CHARS = 150
"""How much of a username its key keeps (Django's usernames are at most 150 characters)."""


def client_address(request: HttpRequest) -> str:
    """The client's address: ``REMOTE_ADDR``, or the first hop of ``X-Forwarded-For`` when
    ``LITERATE_TRUSTED_PROXY`` is set and that hop is an IP address."""
    remote = str(request.META.get("REMOTE_ADDR") or "unknown")
    if not settings.LITERATE_TRUSTED_PROXY:
        return remote
    first = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    try:
        return str(ipaddress.ip_address(first))
    except ValueError:
        return remote


ADDRESS_CHARS = 40
"""How much of an address a username-and-address key keeps (an IPv6 address has 39 characters),
so the key fits the column."""


def _pair(username: str, address: str) -> str:
    return f"pair:{username.casefold()[:KEY_CHARS]}@{address[:ADDRESS_CHARS]}"


def _keys(username: str, address: str) -> list[tuple[str, int]]:
    """Each key a failure of ``username`` at ``address`` counts under, with its limit."""
    keys = [(f"addr:{address[:KEY_CHARS]}", settings.LITERATE_LOGIN_MAX_FAILURES_PER_ADDRESS)]
    if username:  # a blank username counts against the address only (no empty `user:` row)
        user = f"user:{username.casefold()[:KEY_CHARS]}"
        keys = [
            (_pair(username, address), settings.LITERATE_LOGIN_MAX_FAILURES),
            (user, settings.LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME),
            *keys,
        ]
    return keys


def _window() -> timedelta:
    return timedelta(seconds=settings.LITERATE_LOGIN_WINDOW_SECONDS)


def retry_after(username: str, address: str) -> int | None:
    """Seconds until this username may try again from this address, or ``None`` when none of
    its three counts is over its limit."""
    now = clock()
    waits = []
    for key, limit in _keys(username, address):
        times = list(
            LoginFailure.objects.filter(key=key, at__gt=now - _window())
            .order_by("at")
            .values_list("at", flat=True)
        )
        if len(times) >= limit:  # free again once all but limit - 1 of them are out of the window
            free_at = times[len(times) - limit] + _window()
            waits.append(max(1, math.ceil((free_at - now).total_seconds())))
    return max(waits) if waits else None


def record_failure(username: str, address: str) -> None:
    """Count one wrong password against the username at the address, the username and the
    address; delete rows past the window."""
    now = clock()
    LoginFailure.objects.filter(at__lte=now - _window()).delete()
    LoginFailure.objects.bulk_create(
        [LoginFailure(key=key, at=now) for key, _ in _keys(username, address)]
    )


def clear(username: str, address: str) -> None:
    """Forget the username's failures at this address (it logged in from there); a blank username
    has none to forget. Its total across addresses stays, or each log-in of the person would give
    someone guessing from elsewhere a fresh count."""
    if not username:
        return
    LoginFailure.objects.filter(key=_pair(username, address)).delete()


def too_many(seconds: int, what: str = "failed log-ins") -> str:
    """The message of a refused attempt, saying when to try again."""
    minutes = math.ceil(seconds / 60)
    when = "in a minute" if minutes <= 1 else f"in {minutes} minutes"
    return f"Too many {what}: try again {when}."
