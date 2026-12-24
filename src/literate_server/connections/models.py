"""The ``model_connections`` table (H13-6a): one row per connection a person saved."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone

from literate.runtime.connection import KINDS


class ModelConnection(models.Model):
    """A person's connection to a model. ``key_token`` is the API key encrypted with the server's
    secret (:mod:`literate_server.connections.secret`), blank when there is none; only its last
    four characters are kept in the clear, to show which key is set."""

    owner: models.ForeignKey[Any, Any] = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="model_connections"
    )
    name: models.CharField[str, str] = models.CharField(max_length=100)
    kind: models.CharField[str, str] = models.CharField(
        max_length=32, choices=[(k, k) for k in KINDS]
    )
    base_url: models.CharField[str, str] = models.CharField(max_length=300, blank=True)
    model: models.CharField[str, str] = models.CharField(max_length=100)
    key_token: models.TextField[str, str] = models.TextField(blank=True)
    key_last4: models.CharField[str, str] = models.CharField(max_length=4, blank=True)
    price_in: models.FloatField[float | None, float | None] = models.FloatField(null=True)
    price_out: models.FloatField[float | None, float | None] = models.FloatField(null=True)
    updated: models.DateTimeField[datetime, datetime] = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "model_connections"
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="model_connections_owner_name")
        ]

    def __str__(self) -> str:
        """Its name and kind: never the key."""
        return f"{self.name} ({self.kind})"
