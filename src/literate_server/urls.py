"""URL routes: the API under ``/api``, the admin page under ``/admin`` (H12-5a) and the built web UI
everywhere else (SPEC §3.10). ``/static`` (the admin's files) is answered by WhiteNoise before the
routes; it is kept out of the catch-all so a missing file is a plain 404."""

from django.urls import path, re_path

from literate_server import web
from literate_server.admin import site
from literate_server.api import api

urlpatterns = [
    path("api/", api.urls),
    path("admin/", site.urls),
    re_path(r"^(?!(?:api|admin|static)(?:/|$))(?P<path>.*)$", web.web_ui),
]
