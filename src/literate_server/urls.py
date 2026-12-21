"""URL routes: the API under ``/api`` (SPEC §3.10)."""

from django.urls import path

from literate_server.api import api

urlpatterns = [path("api/", api.urls)]
