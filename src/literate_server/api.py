"""The django-ninja API, mounted under ``/api`` (SPEC §3.10). Routes are ported here in H10-4.

:func:`create_api` takes where the files live and how a runtime is built, and builds the
:class:`~literate.api.context.ApiContext` the routes share over the Postgres store, with the
per-project lock as a Postgres advisory lock (:mod:`literate_server.locks`). Errors answer as the
FastAPI app's did (removed in H10-6b), so the web UI saw no change:
``{"detail": <message>}`` with the status :data:`~literate.api.context.ERROR_STATUS` gives.

Every route needs a logged-in session (:class:`~literate_server.auth.LoggedIn`, H12-1) except
``/api/health`` and the log-in routes of :mod:`literate_server.auth`; on a project's routes it
also checks the caller's role in that project (:class:`~literate_server.members.Member`, H12-2).
The ``by`` of every write is the logged-in user, whatever the client sent
(:mod:`literate_server.actor`, H12-3).
"""

from __future__ import annotations

import importlib
import json
import logging
from collections.abc import Callable
from pathlib import Path

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI, Status
from ninja.errors import HttpError

from literate.api.context import (
    ERROR_STATUS,
    ApiContext,
    RuntimeFactory,
    runtime_chooser,
)
from literate.runtime.select import make_runtime
from literate_server import actor, auth, members
from literate_server.connections.address import check_address
from literate_server.connections.lookup import connection_for
from literate_server.jobs import CeleryJobs
from literate_server.locks import advisory_locks
from literate_server.store.postgres import PostgresStore

log = logging.getLogger(__name__)

ROUTE_MODULES: tuple[str, ...] = (
    "literate_server.routes.scoping",  # H10-4b: before H10-4a (its …/scoping/run)
    "literate_server.routes.data_use",  # H12-4b: where papers are sent
    "literate_server.routes.projects",  # H10-4a
    "literate_server.routes.gather",  # H10-4c
    "literate_server.routes.screening",  # H10-4d1
    "literate_server.routes.fulltext",  # H10-4d2
    "literate_server.routes.dual",  # H10-4d2
    "literate_server.routes.appraisal",  # H10-4f
    "literate_server.routes.reports",  # H10-4g
    "literate_server.routes.answers",  # H10-4e
    "literate_server.routes.config",  # H10-4h
    "literate_server.routes.members",  # H12-2b: the server's own, not a port group
    "literate_server.routes.feedback",  # H12-5b: the Feedback button
    "literate_server.routes.connections",  # H13-6a: a person's own model connections
    "literate_server.routes.attempts",  # H13-4a: attempts of a project
)
"""Modules of :mod:`literate_server.routes` with a ``register(api, ctx)`` function, one per port
group of ``docs/port/routes.md``; each group's PR adds its line (and removes the group from
``UNPORTED`` in ``tests/api/backends.py``). Django matches paths in registration order, so a
module with a literal path that a parameter path of an earlier module also matches
(``…/scoping/run`` against H10-4a's ``…/{checkpoint}/run``) is listed before that module."""


class LiterateApi(NinjaAPI):
    """A :class:`NinjaAPI` that keeps the context its routes were built with."""

    context: ApiContext


DATABASE_DOWN = "The database cannot be reached"


def health(request: HttpRequest) -> Status[dict[str, str]]:
    """Answer ok after a ``SELECT 1``; 503 when the database cannot be reached. The driver's
    reason (which can name the database's host) is logged, and is in the answer only in ``dev``
    (``DEBUG``): the route needs no log-in, so elsewhere anyone could read it (#471)."""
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
                "detail": f"{DATABASE_DOWN}: {reason}" if settings.DEBUG else DATABASE_DOWN,
            },
        )
    return Status(200, {"status": "ok", "database": "ok"})


def _error_handler(
    api: NinjaAPI, status: int
) -> Callable[[HttpRequest, Exception | type[Exception]], HttpResponse]:
    def handler(request: HttpRequest, exc: Exception | type[Exception]) -> HttpResponse:
        return api.create_response(request, {"detail": str(exc)}, status=status)

    return handler


def _internal_error(request: HttpRequest, exc: Exception | type[Exception]) -> HttpResponse:
    """Any other error: logged, and answered as the FastAPI app did (500, plain text)."""
    log.error(
        "%s %s failed", request.method, request.path, exc_info=isinstance(exc, Exception) and exc
    )
    return HttpResponse("Internal Server Error", status=500, content_type="text/plain")


def _too_big(request: HttpRequest, exc: Exception | type[Exception]) -> HttpResponse:
    """A body over ``DATA_UPLOAD_MAX_MEMORY_SIZE``: 422 naming the limit, as the FastAPI app
    refused an oversized import with 422 (#491)."""
    limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    detail = f"the request body is larger than the server's limit of {limit} bytes"
    return HttpResponse(json.dumps({"detail": detail}), status=422, content_type="application/json")


def _no_access(request: HttpRequest, exc: Exception | type[Exception]) -> HttpResponse:
    """The server may not write where its files go (``LITERATE_FILES_DIR``): a 500 that says so,
    instead of a bare "Internal Server Error"."""
    log.error("%s %s: %s", request.method, request.path, exc)
    detail = (
        f"The server cannot write its files: {exc}. Set LITERATE_FILES_DIR to a folder it may"
        " write to."
    )
    return HttpResponse(json.dumps({"detail": detail}), status=500, content_type="application/json")


PARSE_ERROR = "Cannot parse request body"
"""What django-ninja says when a body is not valid JSON (an ``HttpError`` with status 400)."""


def _http_error(request: HttpRequest, exc: Exception | type[Exception]) -> HttpResponse:
    """django-ninja's own errors, as ``{"detail"}``; a body that does not parse is a 422, as in
    the FastAPI app it replaced."""
    assert isinstance(exc, HttpError)
    status = 422 if exc.status_code == 400 and str(exc).startswith(PARSE_ERROR) else exc.status_code
    return HttpResponse(
        json.dumps({"detail": str(exc)}), status=status, content_type="application/json"
    )


def create_api(
    files_dir: Path | None = None,
    runtime_factory: RuntimeFactory | None = None,
    *,
    urls_namespace: str = "api",
) -> LiterateApi:
    """The API over the Postgres store, its file bytes under ``files_dir`` (default: the
    ``LITERATE_FILES_DIR`` setting).

    ``runtime_factory`` builds the runtime a route checks before it starts an agent job (default
    :func:`make_runtime`); the worker builds the job's own (``literate_server.jobs``). Jobs run in
    the Celery worker, their state in Postgres, so no request depends on this process (H10-5).
    """
    root = files_dir if files_dir is not None else Path(settings.LITERATE_FILES_DIR)
    projects = CeleryJobs(root)
    locked, writing = advisory_locks(projects)
    context = ApiContext(
        root=root,
        locked=locked,
        writing=writing,
        runtime_for=runtime_chooser(runtime_factory or make_runtime, connection_for, check_address),
        projects=projects,
        store_type=PostgresStore,
        connection_for=connection_for,
    )
    api = LiterateApi(
        title="Literate",
        urls_namespace=urls_namespace,
        auth=members.Member(),  # a session (H12-1), then the project's role (H12-2)
        # ninja's docs page and schema are plain views outside `auth`: not served (H12-1)
        docs_url=None,
        openapi_url=None,
    )
    api.context = context
    api.get("/health", auth=None, response={200: dict[str, str], 503: dict[str, str]})(health)
    auth.register(api)
    for error, status in ERROR_STATUS.items():  # the codes the FastAPI app answered with
        api.add_exception_handler(error, _error_handler(api, status))
    api.add_exception_handler(HttpError, _http_error)
    api.add_exception_handler(RequestDataTooBig, _too_big)
    api.add_exception_handler(PermissionError, _no_access)
    api.add_exception_handler(Exception, _internal_error)
    for module in ROUTE_MODULES:
        importlib.import_module(module).register(api, context)
    actor.record_the_session_user(api)  # every `by` is the logged-in user (H12-3)
    return api


api = create_api()
"""The server's API (``literate_server.urls``). It runs no background job itself (the worker
does), so a web process can stop at any time; the upload's ingest runs inside its request."""
