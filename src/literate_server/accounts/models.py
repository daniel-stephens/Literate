"""The accounts app's own table (H12-4a): failed log-ins, counted by
:mod:`literate_server.ratelimit`."""

from __future__ import annotations

from datetime import datetime

from django.db import models


class LoginFailure(models.Model):
    """One failed log-in, kept three times: under ``pair:<username>@<address>``, under
    ``user:<username>`` (the username's total) and under ``addr:<address>``.

    Rows older than the window are deleted whenever one is written, so the table stays small."""

    key: models.CharField[str, str] = models.CharField(max_length=200)
    at: models.DateTimeField[datetime, datetime] = models.DateTimeField(db_index=True)

    class Meta:
        db_table = "login_failures"
        indexes = [models.Index(fields=["key", "at"], name="login_failures_key_at")]

    def __str__(self) -> str:
        return f"{self.key} at {self.at.isoformat()}"
