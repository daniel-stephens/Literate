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
from ninja import Field, NinjaAPI, Schema, Status
from ninja.errors import HttpError

from literate.api.context import ApiContext
from literate.core.store import ProjectNotFoundError
from literate_server.feedback.models import MAX_PAGE, MAX_TEXT, Feedback
from literate_server.members import NO_PROJECT, role_of

PER_HOUR = 20
"""How many comments a user may send in an hour."""
WINDOW = timedelta(hours=1)
BLANK = "Write something before sending"
TOO_LONG = f"Feedback can be at most {MAX_TEXT} characters"
TOO_MANY = "You have sent a lot of feedback in the last hour: try again in {minutes} minutes"

clock: Callable[[], datetime] = timezone.now
"""The time now; the tests put in a fake clock."""


class FeedbackIn(Schema):
    """What the Feedback dialog sends; any other field (a ``user``) is ignored."""

    text: str
    kind: Literal["problem", "idea", "other"]
    page: str = Field("", max_length=MAX_PAGE)
    project: str = ""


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
        text = body.text.strip()
        if not text:
            raise HttpError(422, BLANK)
        if len(text) > MAX_TEXT:
            raise HttpError(422, TOO_LONG)
        project = body.project.strip()
        if project and role_of(request.user, project) is None:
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
            page=body.page.split("?", 1)[0],
            text=text,
            kind=body.kind,
        )
        return Status(201, {"id": row.pk})
