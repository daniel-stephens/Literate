"""Django's own 404 and 405 under ``/api`` answer as the FastAPI app's did (SPEC §3.10)."""

from __future__ import annotations

import json
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

DETAILS = {404: "Not Found", 405: "Method Not Allowed"}


class JsonErrors:
    """Turn a 404 (no such path) or a 405 (wrong method) under ``/api/`` that is not already JSON
    into ``{"detail": "Not Found"}`` or ``{"detail": "Method Not Allowed"}``, keeping ``Allow``."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """The view's response, its error body replaced where needed."""
        response = self.get_response(request)
        detail = DETAILS.get(response.status_code)
        if (
            detail is None
            or not request.path.startswith("/api/")
            or response.get("Content-Type", "").startswith("application/json")
        ):
            return response
        replaced = HttpResponse(
            json.dumps({"detail": detail}),
            status=response.status_code,
            content_type="application/json",
        )
        if response.has_header("Allow"):
            replaced["Allow"] = response["Allow"]
        return replaced
