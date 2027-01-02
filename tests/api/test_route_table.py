"""``docs/port/routes.md`` lists every route of the Django server exactly once, with its port group
(#472; the FastAPI app it was checked against until H10-6b)."""

from __future__ import annotations

import inspect
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest

from tests.api.backends import route_table

pytestmark = pytest.mark.postgres  # Django is set up only with a database (tests/conftest.py)

GROUPS = {f"H10-4{letter}" for letter in "abcdefgh"}
OWN = {
    ("GET", "/data-use"),  # where papers are sent (H12-4b, literate_server.routes.data_use)
    ("GET", "/health"),
    ("GET", "/users"),  # members (H12-2b, literate_server.routes.members)
    ("GET", "/projects/{slug}/members"),
    ("PUT", "/projects/{slug}/members/{username}"),
    ("DELETE", "/projects/{slug}/members/{username}"),
    ("POST", "/auth/login"),  # logins (H12-1, literate_server.auth)
    ("POST", "/auth/logout"),
    ("POST", "/auth/password"),  # changing one's own password (#994)
    ("GET", "/auth/me"),
    ("POST", "/feedback"),  # the Feedback button (H12-5b, literate_server.routes.feedback)
    ("GET", "/connections"),  # model connections (H13-6a, literate_server.routes.connections)
    ("POST", "/connections"),
    ("PUT", "/connections/{connection_id}"),
    ("DELETE", "/connections/{connection_id}"),
    ("POST", "/connections/{connection_id}/check"),  # asks the provider for its models (#1043)
    ("POST", "/connections/models"),  # lists the models a key can use (#1054)
    ("GET", "/projects/{slug}/attempts"),  # attempts (H13-4a, literate_server.routes.attempts)
    ("POST", "/projects/{slug}/attempts"),
}
"""Routes of the server itself, not ported from the FastAPI app (H10-1, H12-1 to H13-6a, H13-4a)."""


def _server_routes() -> dict[tuple[str, str], Callable[..., Any]]:
    """``(method, path) -> handler`` for every operation of the server's API, under ``/api``."""
    from literate_server.api import api

    found: dict[tuple[str, str], Callable[..., Any]] = {}
    for _prefix, router in api._routers:
        for path, view in router.path_operations.items():
            for operation in view.operations:
                for method in operation.methods:
                    assert (method, path) not in found, (method, path)
                    found[(method, path)] = operation.view_func
    return found


def test_the_table_lists_every_route_exactly_once() -> None:
    rows = route_table()
    keys = Counter((method, path) for method, path, *_ in rows)
    assert [key for key, n in keys.items() if n > 1] == []
    server = set(_server_routes()) - OWN
    assert sorted(server - set(keys)) == [], "add these routes to docs/port/routes.md"
    assert sorted(set(keys) - server) == [], "these rows name no route"


def test_each_row_names_its_handler_group_and_stream() -> None:
    server = _server_routes()
    for method, path, function, group, lock, stream in route_table():
        handler = server[(method, path)]
        assert function == f"{handler.__module__.rsplit('.', 1)[-1]}.{handler.__name__}", path
        assert group in GROUPS and lock in {"write", "read", "no"}, path
        source = inspect.getsource(handler)
        streams_file = any(s in source for s in ("open_file", "open_report", "FileStream("))
        expected = (
            "SSE"
            if "event_stream" in source
            else "NDJSON"
            if "chat_lines" in source  # the chat's streamed reply (#1088)
            else "file"
            if streams_file
            else "no"
        )
        assert stream == expected, path
