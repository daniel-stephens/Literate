"""The ``activity`` table: append-only rows of who did what (H12-4b)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, NoReturn

from django.db import models

APPEND_ONLY = "activity rows are append-only: they are never changed or deleted by the app"


class ActivityQuerySet(models.QuerySet["Activity"]):
    """Refuses bulk updates and deletes; :func:`literate_server.activity.record.prune` is the one
    way rows leave the table."""

    def update(self, **kwargs: Any) -> NoReturn:
        """Refused: rows are append-only."""
        raise PermissionError(APPEND_ONLY)

    def delete(self) -> NoReturn:
        """Refused: rows are append-only."""
        raise PermissionError(APPEND_ONLY)


class Activity(models.Model):
    """One event: a write under ``/api``, a log-in or log-out, or an admin command.

    ``username`` is blank when nobody is known (a failed log-in for a name with no account);
    ``project`` is blank outside a project's routes; ``method`` and ``route`` are blank and
    ``status`` is ``None`` for a command."""

    at: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_index=True)
    username: models.CharField[str, str] = models.CharField(max_length=150, blank=True)
    address: models.CharField[str, str] = models.CharField(max_length=150, blank=True)
    kind: models.CharField[str, str] = models.CharField(max_length=32)
    project: models.CharField[str, str] = models.CharField(max_length=200, blank=True)
    method: models.CharField[str, str] = models.CharField(max_length=10, blank=True)
    route: models.CharField[str, str] = models.CharField(max_length=300, blank=True)
    status: models.IntegerField[int | None, int | None] = models.IntegerField(null=True)

    objects = ActivityQuerySet.as_manager()

    class Meta:
        db_table = "activity"
        indexes = [
            models.Index(fields=["username", "at"], name="activity_username_at"),
            models.Index(fields=["project", "at"], name="activity_project_at"),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Insert a new row; a saved row is never changed."""
        if not self._state.adding:
            raise PermissionError(APPEND_ONLY)
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        """Refused: rows are append-only."""
        raise PermissionError(APPEND_ONLY)

    def __str__(self) -> str:
        return f"{self.at.isoformat()} {self.username or '-'} {self.kind}"
