"""URL routes: the API under ``/api`` and the built web UI everywhere else (SPEC §3.10)."""

from django.urls import path, re_path

from literate_server import web
from literate_server.api import api

urlpatterns = [
    path("api/", api.urls),
    re_path(r"^(?!api(?:/|$))(?P<path>.*)$", web.web_ui),  # anything not under /api
]
