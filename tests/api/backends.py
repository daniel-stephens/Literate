"""The API test suite's server (H10-4, H10-6b, SPEC §3.10).

The ``backend`` fixture is the Django server: the django-ninja API under ``/api``, through Django's
ASGI handler, over :class:`~literate_server.store.postgres.PostgresStore` with its file volume in
``tmp_path``. A test asks the backend for what it needs instead of building it::

    def test_x(backend: ApiBackend) -> None:
        client = backend.client(runtime_factory=factory)   # paths without /api: "/projects/…"
        backend.create("demo")                            # a project in the server's store
        store = backend.open("demo")                      # read what the routes wrote

``ProjectFlow.create`` and ``ProjectFlow.open`` (and so the test helpers that build a project with
them) use the Postgres store, and a project made so is owned by :data:`TEST_USER` (H12-2); a test
that opens ``ProjectStore`` itself uses ``backend.open`` instead. The tests ran on the FastAPI app
too until H10-6b removed it.

**Jobs run in Celery.** The first Django client starts one Celery worker for the session,
in this process, on the in-memory broker (no Redis): its threads run the jobs the routes send, as
the worker service does, with the client's runtime factory. A test ends by waiting for the jobs its
servers started, then empties the tables.

**Logged in.** Every route but health and log-in needs a session (H12-1): a client is logged in
as :data:`TEST_USER` (or the ``user`` it is given) at its first request, with the CSRF token sent
on every write, as the web UI
does. ``backend.client(login=False)`` is a client without a session, for the tests of the 401s.

The database is touched only once a test sends a request or opens a store, and the store's tables
are emptied after such a test (``TRUNCATE``). Requests run on their own threads with their own
connections, as under uvicorn, which is why the tables are emptied rather than rolled back.
"""

from __future__ import annotations

import inspect
import os
import re
import threading
import typing
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from literate.api.context import ApiContext, RuntimeFactory
from literate.core.flow import ProjectFlow
from literate.core.store_api import Store

TEST_USER = "dana"
"""The user an API test's client is logged in as: the ``HUMAN`` of the tests, since the server
records the session's user as ``by`` (H12-3)."""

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


class ApiClient(TestClient):
    """A :class:`TestClient` of the server that lets the test use the database at its first
    request."""

    def __init__(
        self,
        app: Any,
        backend: ApiBackend,
        context: ApiContext,
        *,
        login: bool = True,
        user: str = TEST_USER,
        **kwargs: Any,
    ) -> None:
        super().__init__(app, **kwargs)
        self.backend = backend
        self._login = login
        self._user = user
        self._kwargs = kwargs
        self._login_lock = threading.Lock()  # tests send from several threads
        self.context = context
        """The server's context: what its routes are built with."""
        self._add_route: Callable[[str, str, Callable[..., Any]], None] | None = None

    def add_route(self, method: str, path: str, fn: Callable[..., Any]) -> None:
        """Serve ``fn`` at ``method path`` (before the first request): a test's own route, to
        exercise the server's error handling and locks. ``fn`` takes the path's parameters by name
        and returns a JSON-able value."""
        assert self._add_route is not None
        self._add_route(method, path, fn)

    def as_user(self, username: str, *slugs: str, role: str = "reviewer") -> ApiClient:
        """A client of the same server logged in as ``username`` (made if missing), with ``role``
        in each of ``slugs``: the server records the session's user as ``by`` (H12-3), so a test
        of who may act logs in as them."""
        for slug in slugs:
            self.backend.own(slug, username, role)
        other = ApiClient(self.app, self.backend, self.context, user=username, **self._kwargs)
        other._add_route = self._add_route
        return other

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        """Send ``request``, the test's database in use first."""
        self.backend.database()
        return super().send(request, **kwargs)

    def build_request(self, *args: Any, **kwargs: Any) -> httpx.Request:
        """The request, this client logged in before its first one (unless ``login=False``)."""
        with self._login_lock:
            if self._login:
                self.log_in(self._user)
                self._login = False
        return super().build_request(*args, **kwargs)

    def log_in(self, username: str = TEST_USER) -> None:
        """Give this client a logged-in session as ``username`` (made if missing) and a CSRF
        token, without the password check (which ``tests/server/test_auth.py`` tests)."""
        from django.conf import settings
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.utils.crypto import get_random_string

        self.backend.database()
        user, created = get_user_model().objects.get_or_create(username=username)
        if created:
            user.set_unusable_password()
            user.save()
        logged_in = Client()
        logged_in.force_login(user)
        session = logged_in.cookies[settings.SESSION_COOKIE_NAME].value
        token = get_random_string(32)  # a CSRF secret: the cookie and the header must match
        self.cookies.set(settings.SESSION_COOKIE_NAME, session)
        self.cookies.set(settings.CSRF_COOKIE_NAME, token)
        self.headers["X-CSRFToken"] = token


@dataclass
class ApiBackend:
    """The server under test and its store; see the module docstring."""

    root: Path
    request: pytest.FixtureRequest
    _stack: ExitStack = field(default_factory=ExitStack)
    _database: bool = False
    _contexts: list[ApiContext] = field(default_factory=list)

    @property
    def store_type(self) -> type[Store]:
        """The store the server keeps projects in (the database in use first)."""
        self.database()
        from literate_server.store.postgres import PostgresStore

        return PostgresStore

    def open(self, slug: str) -> Store:
        """Open a project in this backend's store, under :attr:`root`."""
        return self.store_type.open(self.root, slug)

    def create(
        self, slug: str = "demo", name: str = "Demo", review_type: str = "scoping"
    ) -> ProjectFlow:
        """Create a project as ``POST /projects`` would, without the API, owned by
        :data:`TEST_USER`."""
        flow = ProjectFlow.create(self.root, slug, name, review_type, store_type=self.store_type)
        self.own(slug)
        return flow

    def own(self, slug: str, username: str = TEST_USER, role: str = "owner") -> None:
        """Give ``username`` (made if missing) ``role`` in project ``slug`` (H12-2)."""
        from django.contrib.auth import get_user_model

        from literate_server.members import add_member

        self.database()
        user, created = get_user_model().objects.get_or_create(username=username)
        if created:
            user.set_unusable_password()
            user.save()
        add_member(slug, user, role)

    def client(
        self,
        runtime_factory: RuntimeFactory | None = None,
        *,
        root: Path | None = None,
        raise_server_exceptions: bool = True,
        login: bool = True,
        user: str = TEST_USER,
    ) -> ApiClient:
        """A client of a new server over ``root`` (default :attr:`root`); paths are written
        without ``/api``, which the client adds. ``login=False``: a client without a session;
        ``user``: the account it logs in as (made if missing; its role is :meth:`own`'s)."""
        where = root if root is not None else self.root
        return self._django_client(where, runtime_factory, raise_server_exceptions, login, user)

    def database(self) -> None:
        """Let this test use the Postgres test database (once per test)."""
        if self._database:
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
        tables = [  # the store's, log-ins (H12-4a), activity (H12-4b), feedback (H12-5b), admin
            model._meta.db_table
            for app in ("store", "accounts", "activity", "feedback", "connections", "admin")
            for model in apps.get_app_config(app).get_models()
        ]
        with connection.cursor() as cursor:
            cursor.execute(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
        connection.close()

    def _django_client(
        self,
        root: Path,
        runtime_factory: RuntimeFactory | None,
        raise_server_exceptions: bool,
        login: bool,
        user: str = TEST_USER,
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
            login=login,
            user=user,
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
        store = self._backend.store_type.create(*args, **kwargs)
        self._backend.own(store.slug)
        return store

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


@pytest.fixture
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ApiBackend]:
    """The server under test: the Django server over Postgres."""
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("DATABASE_URL is not set: run `make test`, which starts Postgres")
    chosen = ApiBackend(tmp_path, request)
    # every ProjectFlow.create/open of the test (and of the helpers it calls) uses Postgres
    patch = pytest.MonkeyPatch()  # its own: a test's monkeypatch.undo() must not undo it
    patch.setattr("literate.core.flow.ProjectStore", _PostgresOnDemand(chosen))
    chosen._stack.callback(patch.undo)
    try:
        yield chosen
    finally:
        chosen.close()
