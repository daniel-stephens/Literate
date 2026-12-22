"""``docs/port/routes.md`` lists every FastAPI route exactly once, with its port group (#472)."""

from __future__ import annotations

import inspect
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi.routing import APIRoute

from literate.api.app import create_app
from tests.api.backends import route_table

GROUPS = {f"H10-4{letter}" for letter in "abcdefgh"}


def _routes(routes: list[Any]) -> Iterator[APIRoute]:
    """Every APIRoute, including those of included routers (kept unflattened by FastAPI)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from _routes(route.original_router.routes)


def _app_routes(tmp_path: Path) -> dict[tuple[str, str], APIRoute]:
    app = create_app(tmp_path)
    found = {(m, r.path): r for r in _routes(app.routes) for m in r.methods}
    assert set(app.openapi()["paths"]) == {path for _, path in found}  # the walk misses nothing
    return found


def test_the_table_lists_every_route_exactly_once(tmp_path: Path) -> None:
    rows = route_table()
    keys = Counter((method, path) for method, path, *_ in rows)
    assert [key for key, n in keys.items() if n > 1] == []
    app = _app_routes(tmp_path)
    assert sorted(set(app) - set(keys)) == [], "add these routes to docs/port/routes.md"
    assert sorted(set(keys) - set(app)) == [], "these rows name no route"


def test_each_row_names_its_function_group_and_stream(tmp_path: Path) -> None:
    app = _app_routes(tmp_path)
    for method, path, function, group, lock, stream in route_table():
        endpoint = app[(method, path)].endpoint
        assert function == f"{endpoint.__module__.rsplit('.', 1)[-1]}.{endpoint.__name__}", path
        assert group in GROUPS and lock in {"write", "read", "no"}, path
        source = inspect.getsource(endpoint)
        streams_file = any(s in source for s in ("open_file", "open_report", "FileResponse"))
        expected = "SSE" if "_event_stream" in source else "file" if streams_file else "no"
        assert stream == expected, path
