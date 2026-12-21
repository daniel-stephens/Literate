"""The django-ninja API, mounted under ``/api`` (SPEC §3.10). Routes are ported here in H10-4."""

from __future__ import annotations

import logging

from django.db import DatabaseError, connection
from django.http import HttpRequest
from ninja import NinjaAPI, Status

log = logging.getLogger(__name__)

api = NinjaAPI(title="Literate", urls_namespace="api")


@api.get("/health", response={200: dict[str, str], 503: dict[str, str]})
def health(request: HttpRequest) -> Status[dict[str, str]]:
    """Answer ok after a ``SELECT 1``; 503 with the reason when the database cannot be reached."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError as exc:
        log.error("health: the database cannot be reached: %s", exc)
        reason = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return Status(
            503,
            {
                "status": "error",
                "database": "unreachable",
                "detail": f"The database cannot be reached: {reason}",
            },
        )
    return Status(200, {"status": "ok", "database": "ok"})
