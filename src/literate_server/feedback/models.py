"""The ``feedback`` table (H12-5b): one row per comment sent with the Feedback button."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone

KINDS = ("problem", "idea", "other")
STATUSES = ("new", "read", "done")
MAX_TEXT = 5000
MAX_PAGE = 500


class Feedback(models.Model):
    """A comment: who sent it (deleting that account is refused: deactivate it instead), from
    which project (blank outside one) and page (the web UI's path), its kind, and whether an
    admin has read or dealt with it."""

    created: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now, db_index=True
    )
    user: models.ForeignKey[Any, Any] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="feedback"
    )
    project: models.CharField[str, str] = models.CharField(max_length=200, blank=True)
    page: models.CharField[str, str] = models.CharField(max_length=MAX_PAGE, blank=True)
    text: models.TextField[str, str] = models.TextField()
    kind: models.CharField[str, str] = models.CharField(
        max_length=16, choices=[(k, k) for k in KINDS]
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=16, choices=[(s, s) for s in STATUSES], default="new"
    )

    class Meta:
        db_table = "feedback"
        verbose_name_plural = "feedback"
        indexes = [models.Index(fields=["user", "created"], name="feedback_user_created")]

    def __str__(self) -> str:
        """Kind, sender and time: never the text (the admin's activity rows use this)."""
        return f"{self.kind} from {self.user.get_username()} at {self.created:%Y-%m-%d %H:%M}"
