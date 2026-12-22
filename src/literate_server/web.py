"""The built web UI, served by Django beside ``/api`` (SPEC §3.10).

``npm run build`` in ``web/`` writes the UI to ``web/dist`` (``LITERATE_WEB_DIR``): ``index.html``
and its hashed files under ``assets/``. A path that names a file of the build answers that file; any
other path outside ``/api`` answers ``index.html``, so the UI handles its own pages. Hashed assets
never change under one name, so they are cached for a year; ``index.html`` and the other files
are revalidated on every load (an ``ETag`` makes that a 304), so a new build reaches the browser
at once.

The build is a handful of small files: each is read into an ``HttpResponse`` rather than streamed,
which also keeps ASGI from consuming a synchronous file iterator. Compression is Caddy's (H11).
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.utils.cache import get_conditional_response

ASSETS = "assets/"
"""Vite's folder of content-hashed files."""
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
NOT_BUILT = (
    "The web UI is not built: run `npm run build` in web/ (`make web-check` does), "
    "or set LITERATE_WEB_DIR to a built web UI."
)
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".ico": "image/x-icon",
}
"""Content types that must not depend on the system's ``mime.types`` (absent from slim images)."""


def web_ui(request: HttpRequest, path: str) -> HttpResponse:
    """Answer ``path`` from the built web UI: its file, else ``index.html``; 404 for a missing
    file (a path whose last part has a dot, or anything under ``assets/``) or with no build."""
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    root = Path(settings.LITERATE_WEB_DIR)
    index = root / "index.html"
    if not index.is_file():
        return _plain(404, NOT_BUILT)
    found = _file(root, path)
    if found is not None:
        return _send(request, found, IMMUTABLE if path.startswith(ASSETS) else REVALIDATE)
    if path.startswith(ASSETS) or "." in path.rsplit("/", 1)[-1]:
        return _plain(404, "Not Found")
    return _send(request, index, REVALIDATE)


def _file(root: Path, path: str) -> Path | None:
    """The file of the build at ``path``, or ``None`` (none there, or outside the build)."""
    if not path or "\x00" in path:
        return None
    base = root.resolve()
    candidate = (base / path).resolve()
    if not candidate.is_relative_to(base) or not candidate.is_file():
        return None
    return candidate


def _send(request: HttpRequest, file: Path, cache_control: str) -> HttpResponse:
    stat = file.stat()
    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
    unchanged = get_conditional_response(request, etag=etag)
    if unchanged is not None:  # a 304 for a matching If-None-Match
        unchanged["Cache-Control"] = cache_control
        return unchanged
    content_type = TYPES.get(file.suffix.lower()) or (
        mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    )
    response = HttpResponse(file.read_bytes(), content_type=content_type)
    response["ETag"] = etag
    response["Cache-Control"] = cache_control
    return response


def _plain(status: int, text: str) -> HttpResponse:
    return HttpResponse(text, status=status, content_type="text/plain; charset=utf-8")
