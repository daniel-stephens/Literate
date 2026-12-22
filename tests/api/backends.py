"""One API test suite for both servers (H10-4, SPEC §3.10).

The ``backend`` fixture runs a test twice: on ``fastapi`` (``create_app`` over the folder store in
``tmp_path``) and on ``django`` (the django-ninja API under ``/api``, through Django's ASGI handler,
over :class:`~literate_server.store.postgres.PostgresStore` with its file volume in ``tmp_path``).
A test asks the backend for what it needs instead of building it::

    def test_x(backend: ApiBackend) -> None:
        client = backend.client(runtime_factory=factory)   # paths as in FastAPI: "/projects/…"
        backend.create("demo")                            # a project in the backend's store
        store = backend.open("demo")                      # read what the routes wrote

**Unported routes are skipped on Django.** Each request the Django client sends is looked up in
``docs/port/routes.md``; when the route's group is in :data:`UNPORTED`, the test is skipped there
with "route group H10-4x not ported yet". Porting a group is: add its handlers to
``literate_server.routes``, remove the group from :data:`UNPORTED`, and make its tests pass on both
backends. On Django, ``ProjectFlow.create`` and ``ProjectFlow.open`` (and so the test helpers
that build a project with them) use the Postgres store; a test that opens ``ProjectStore`` itself
uses ``backend.open`` instead. A test that must reach past the API into the folder (files on
disk) is marked ``@pytest.mark.folder_only("why")`` and runs on FastAPI only.

**Jobs on Django run in Celery.** The first Django client starts one Celery worker for the session,
in this process, on the in-memory broker (no Redis): its threads run the jobs the routes send, as
the worker service does, with the client's runtime factory. A test ends by waiting for the jobs its
servers started, then empties the tables.

On Django the database is touched only once a test sends a request to a ported route or opens a
store, and the store's tables are emptied after such a test (``TRUNCATE``), so a test skipped at
its first request costs no database work. Requests run on their own threads with their own
connections, as under uvicorn, which is why the tables are emptied rather than rolled back.
"""

from __future__ import annotations

import inspect
import os
import re
import typing
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from literate.api.context import ApiContext, RuntimeFactory
from literate.core.flow import ProjectFlow
from literate.core.store_api import Store

UNPORTED: frozenset[str] = frozenset(f"H10-4{letter}" for letter in "h")
"""Route groups of ``docs/port/routes.md`` the Django server does not serve yet; a group's PR
removes it."""
PARTS: dict[str, dict[str, str]] = {
    "H10-4d": {"app": "H10-4d1", "fulltext": "H10-4d2", "dual": "H10-4d2"},
}
"""A group ported in parts: the part of each of its routes, by the module of the route's
function in the table (``app.decide`` is in ``app``). A group leaves once every part is ported."""

BACKENDS = ("fastapi", "django")
TABLE = Path(__file__).resolve().parents[2] / "docs" / "port" / "routes.md"
ROW = re.compile(
    r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)` \| `([^`]+)` \| (\S+) \| (\S+) \| (\S+) \|$"
)


def route_table() -> list[tuple[str, ...]]:
    """The rows of ``docs/port/routes.md``: method, path, function, group, lock, stream."""
    lines = [
        line for line in TABLE.read_text(encoding="utf-8").splitlines() if line.startswith("|")
    ]
    rows = [ROW.match(line) for line in lines[2:]]  # after the header and its rule
    assert all(rows), [line for line, m in zip(lines[2:], rows, strict=True) if not m]
    return [m.groups() for m in rows if m]


@cache
def _patterns() -> list[tuple[int, re.Pattern[str], str, str, str]]:
    """``(parameters, regex, method, path, group)`` per row, most specific path first."""
    found = []
    for method, path, function, group, _lock, _stream in route_table():
        group = PARTS.get(group, {}).get(function.split(".")[0], group)
        regex = re.escape(path)
        regex = re.sub(r"\\\{[^}]+\\\}", "[^/]+", regex)
        found.append((path.count("{"), re.compile(f"^{regex}$"), method, path, group))
    return sorted(found, key=lambda row: row[0])  # stable: table order breaks a tie


def route_of(method: str, path: str) -> tuple[str, str] | None:
    """``(path template, group)`` of the route serving ``method path``, or ``None`` when no row
    of the table matches (``/health``, a test's own route). A literal segment wins over a
    parameter (``…/scoping/run`` over ``…/{checkpoint}/run``), as in the FastAPI app."""
    for _params, regex, row_method, template, group in _patterns():
        if row_method == method and regex.match(path):
            return template, group
    return None


class ApiClient(TestClient):
    """A :class:`TestClient` that skips the test, on Django, at a request to an unported route."""

    def __init__(self, app: Any, backend: ApiBackend, context: ApiContext, **kwargs: Any) -> None:
        super().__init__(app, **kwargs)
        self.backend = backend
        self.context = context
        """The server's context: what its routes are built with."""
        self._add_route: Callable[[str, str, Callable[..., Any]], None] | None = None

    def add_route(self, method: str, path: str, fn: Callable[..., Any]) -> None:
        """Serve ``fn`` at ``method path`` (before the first request), in either server: a test's
        own route, to exercise the server's error handling and locks. ``fn`` takes the path's
        parameters by name and returns a JSON-able value."""
        assert self._add_route is not None
        self._add_route(method, path, fn)

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        """Send ``request``, after skipping the test if its route is not ported yet."""
        self.backend.before_request(request.method, request.url.path)
        return super().send(request, **kwargs)


@dataclass
class ApiBackend:
    """The server under test and its store; see the module docstring."""

    name: str
    root: Path
    request: pytest.FixtureRequest
    _stack: ExitStack = field(default_factory=ExitStack)
    _database: bool = False
    _contexts: list[ApiContext] = field(default_factory=list)

    @property
    def is_django(self) -> bool:
        """Whether this is the Django server."""
        return self.name == "django"

    @property
    def store_type(self) -> type[Store]:
        """The store this backend keeps projects in."""
        if self.is_django:
            self.database()
            from literate_server.store.postgres import PostgresStore

            return PostgresStore
        from literate.core.store import ProjectStore

        return ProjectStore

    def open(self, slug: str) -> Store:
        """Open a project in this backend's store, under :attr:`root`."""
        return self.store_type.open(self.root, slug)

    def create(
        self, slug: str = "demo", name: str = "Demo", review_type: str = "scoping"
    ) -> ProjectFlow:
        """Create a project as ``POST /projects`` would, without the API."""
        return ProjectFlow.create(self.root, slug, name, review_type, store_type=self.store_type)

    def client(
        self,
        runtime_factory: RuntimeFactory | None = None,
        *,
        root: Path | None = None,
        raise_server_exceptions: bool = True,
    ) -> ApiClient:
        """A client of a new server over ``root`` (default :attr:`root`); paths are written as
        for the FastAPI app (the Django client adds ``/api``)."""
        where = root if root is not None else self.root
        if self.is_django:
            return self._django_client(where, runtime_factory, raise_server_exceptions)
        from literate.api.app import create_app

        app = create_app(where, runtime_factory=runtime_factory)
        client = ApiClient(
            app, self, app.state.literate, raise_server_exceptions=raise_server_exceptions
        )

        def add(method: str, path: str, fn: Callable[..., Any]) -> None:
            app.add_api_route(path, fn, methods=[method])

        client._add_route = add
        return client

    def before_request(self, method: str, path: str) -> None:
        """Skip the test at a request to a route of an unported group (Django only)."""
        if not self.is_django:
            return
        path = path.removeprefix("/api")
        route = route_of(method, path)
        if route is not None and route[1] in UNPORTED:
            pytest.skip(f"route group {route[1]} not ported yet ({method} {route[0]})")
        self.database()

    def database(self) -> None:
        """Let this test use the Postgres test database (Django only; once per test)."""
        if not self.is_django or self._database:
            return
        self.request.getfixturevalue("django_db_setup")
        blocker = self.request.getfixturevalue("django_db_blocker")
        self._stack.enter_context(blocker.unblock())
        self._stack.callback(self._empty_tables)
        self._database = True

    def close(self) -> None:
        """Let the servers' jobs finish, then empty the tables this test wrote."""
        for context in self._contexts:
            context.projects.close()
        self._stack.close()

    def _empty_tables(self) -> None:
        from django.apps import apps
        from django.db import connection, connections

        connections.close_all()
        tables = [model._meta.db_table for model in apps.get_app_config("store").get_models()]
        with connection.cursor() as cursor:
            cursor.execute(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
        connection.close()

    def _django_client(
        self, root: Path, runtime_factory: RuntimeFactory | None, raise_server_exceptions: bool
    ) -> ApiClient:
        from django.http import HttpRequest, HttpResponse

        from literate_server import jobs
        from literate_server.api import create_api

        self.request.getfixturevalue("celery_worker")
        jobs.use_runtime_factory(runtime_factory)
        self._stack.callback(jobs.use_runtime_factory, None)
        api = create_api(
            root, runtime_factory, urls_namespace=f"api-{id(self)}-{len(self._contexts)}"
        )
        self._contexts.append(api.context)
        if raise_server_exceptions:  # as Starlette's TestClient does: the test sees the error
            from django.test import override_settings

            def reraise(request: HttpRequest, exc: Exception) -> HttpResponse:
                raise exc

            api.add_exception_handler(Exception, reraise)
            self._stack.enter_context(override_settings(DEBUG_PROPAGATE_EXCEPTIONS=True))
        app = _DjangoApp(api)
        client = ApiClient(
            app,
            self,
            api.context,
            base_url="http://testserver/api/",
            raise_server_exceptions=raise_server_exceptions,
        )

        def add(method: str, path: str, fn: Callable[..., Any]) -> None:
            def view(request: HttpRequest, **params: Any) -> Any:
                return fn(**params)

            hints = typing.get_type_hints(fn)  # the test module's names, not this module's
            parameters = [
                p.replace(annotation=hints.get(p.name, p.annotation))
                for p in inspect.signature(fn).parameters.values()
            ]
            request_param = inspect.Parameter("request", inspect.Parameter.POSITIONAL_OR_KEYWORD)
            view.__signature__ = inspect.Signature([request_param, *parameters])  # type: ignore[attr-defined]
            view.__name__ = fn.__name__
            api.api_operation([method], path)(view)

        client._add_route = add
        return client


class _PostgresOnDemand:
    """``PostgresStore``'s ``create`` and ``open``, letting the test use the database first."""

    def __init__(self, backend: ApiBackend) -> None:
        self._backend = backend

    def create(self, *args: Any, **kwargs: Any) -> Store:
        return self._backend.store_type.create(*args, **kwargs)

    def open(self, *args: Any, **kwargs: Any) -> Store:
        return self._backend.store_type.open(*args, **kwargs)


class _DjangoApp:
    """Django's ASGI handler serving one API under ``/api``, its URLs built at the first request
    (so a test can add routes first)."""

    def __init__(self, api: Any) -> None:
        self._api = api
        self._handler: Any = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self._handler is None:
            self._handler = _handler_for(self._api)
        await self._handler(scope, receive, send)


def _handler_for(api: Any) -> Any:
    from django.core.handlers.asgi import ASGIHandler
    from django.urls import path

    # an object with ``urlpatterns``, hashable (Django caches resolvers by urlconf)
    urlconf = type("Urls", (), {"urlpatterns": [path("api/", api.urls)]})()

    class Handler(ASGIHandler):
        def create_request(self, scope: Any, body_file: Any) -> Any:
            request, error = super().create_request(scope, body_file)
            if request is not None:
                request.urlconf = urlconf  # this API, not the server's ROOT_URLCONF
            return request, error

    return Handler()


@pytest.fixture(scope="session")
def celery_worker() -> Iterator[Any]:
    """One Celery worker for the session, in this process, on the in-memory broker: four threads
    running the jobs the Django server sends. The worker's start-up recovery is not connected (a
    test calls ``literate_server.jobs.recover`` itself)."""
    from celery.contrib.testing.worker import start_worker
    from celery.signals import worker_ready

    from literate_server import jobs
    from literate_server.celery import app

    app.conf.broker_url = "memory://"
    # recovery is connected to the worker's start (a test, since every Django test needs it)
    assert worker_ready.disconnect(jobs._on_worker_ready)
    with start_worker(
        app, pool="threads", concurrency=4, perform_ping_check=False, shutdown_timeout=30
    ) as worker:
        yield worker


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ApiBackend]:
    """The server under test: each test that uses it runs on FastAPI and on Django."""
    name: str = request.param
    if name == "django":
        if not os.environ.get("DATABASE_URL"):
            pytest.skip("DATABASE_URL is not set: run `make test`, which starts Postgres")
        marker = request.node.get_closest_marker("folder_only")
        if marker is not None:
            pytest.skip(f"folder only: {marker.args[0] if marker.args else 'no reason given'}")
    chosen = ApiBackend(name, tmp_path, request)
    if name == "django":
        # every ProjectFlow.create/open of the test (and of the helpers it calls) uses Postgres
        patch = pytest.MonkeyPatch()  # its own: a test's monkeypatch.undo() must not undo it
        patch.setattr("literate.core.flow.ProjectStore", _PostgresOnDemand(chosen))
        chosen._stack.callback(patch.undo)
    try:
        yield chosen
    finally:
        chosen.close()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "folder_only(reason): an API test that runs on the FastAPI app only"
    )
