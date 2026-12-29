"""``POST /feedback`` (H12-5b, SPEC §7 H12-5): a comment from the web UI's Feedback button, saved
with the session's user, the project and the page, and read in the admin page
(:mod:`literate_server.admin`).

The user is always the session's: a ``user`` in the body is ignored. A project named must be one
the caller can see (a member, or a superuser); otherwise 404, the words of the project routes, so a
project's existence is not revealed. Each user may send :data:`PER_HOUR` an hour, counted from
their own rows; over it, 429 with ``Retry-After``. The activity record has the write (route
``/feedback``) but never the text: :class:`~literate_server.activity.record.RecordWrites` reads no
body.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from ninja import NinjaAPI, Schema, Status
from ninja.errors import HttpError

from literate.api.context import ApiContext
from literate.core.paths import SLUG_PATTERN
from literate.core.store import ProjectNotFoundError
from literate_server.feedback.mail import ADMIN_PAGE, queue_feedback_email
from literate_server.feedback.models import MAX_PAGE, MAX_TEXT, Feedback
from literate_server.members import NO_PROJECT, role_of
from literate_server.store.models import Project

PER_HOUR = 20
"""How many comments a user may send in an hour."""
WINDOW = timedelta(hours=1)
BLANK = "Write something before sending"
TOO_LONG = f"Feedback can be at most {MAX_TEXT} characters"
PAGE_TOO_LONG = f"The page can be at most {MAX_PAGE} characters"
UNSTORABLE = "The {what} has a character that cannot be stored (a NUL or a lone surrogate)"
TOO_MANY = "You have sent a lot of feedback in the last hour: try again in {minutes} minutes"

clock: Callable[[], datetime] = timezone.now
"""The time now; the tests put in a fake clock."""


class FeedbackIn(Schema):
    """What the Feedback dialog sends; any other field (a ``user``) is ignored."""

    text: str
    kind: Literal["problem", "idea", "other"]
    page: str = ""
    project: str = ""


def _storable(value: str, what: str) -> None:
    """Refuse with 422, before any query, a value Postgres cannot store (a NUL, a lone
    surrogate), as the store's own writes do."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise HttpError(422, UNSTORABLE.format(what=what)) from None
    if "\x00" in value:
        raise HttpError(422, UNSTORABLE.format(what=what))


def retry_after(user: object) -> int | None:
    """Seconds until ``user`` may send again, or ``None`` when under :data:`PER_HOUR`."""
    now = clock()
    times: list[datetime] = list(
        Feedback.objects.filter(user=user, created__gt=now - WINDOW)
        .order_by("-created")
        .values_list("created", flat=True)[:PER_HOUR]
    )
    if len(times) < PER_HOUR:
        return None
    return max(1, math.ceil((times[-1] + WINDOW - now).total_seconds()))


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add ``POST /feedback`` (any logged-in person; ``ctx`` is not needed)."""

    @api.post("/feedback", response={201: dict[str, int]})
    def send_feedback(
        request: HttpRequest, body: FeedbackIn
    ) -> Status[dict[str, int]] | JsonResponse:
        """Save a comment from the logged-in user; 201 with its ``id``."""
        for value, what in ((body.text, "text"), (body.page, "page"), (body.project, "project")):
            _storable(value, what)
        text = body.text.strip()
        if not text:
            raise HttpError(422, BLANK)
        if len(text) > MAX_TEXT:
            raise HttpError(422, TOO_LONG)
        page = body.page.split("?", 1)[0]  # the query string is dropped before the length check
        if len(page) > MAX_PAGE:
            raise HttpError(422, PAGE_TOO_LONG)
        project = body.project.strip()
        if project and (  # a superuser's role_of does not look the project up
            not SLUG_PATTERN.fullmatch(project)
            or role_of(request.user, project) is None
            or not Project.objects.filter(slug=project).exists()
        ):
            raise ProjectNotFoundError(NO_PROJECT.format(slug=project))
        wait = retry_after(request.user)
        if wait is not None:
            return JsonResponse(
                {"detail": TOO_MANY.format(minutes=math.ceil(wait / 60))},
                status=429,
                headers={"Retry-After": str(wait)},
            )
        row = Feedback.objects.create(
            created=clock(),
            user=request.user,
            project=project,
            page=page,
            text=text,
            kind=body.kind,
        )
        link = request.build_absolute_uri(ADMIN_PAGE.format(pk=row.pk))
        queue_feedback_email(row, link)  # after the commit; never fails the request (#989)
        return Status(201, {"id": row.pk})
