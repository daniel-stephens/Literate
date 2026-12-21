"""The server's tests run against Postgres (pytest-django). `make test` and CI set DATABASE_URL;
without it the tests marked ``postgres`` are skipped with a message saying how to run them."""

from __future__ import annotations

import os

import django
import pytest

if os.environ.get("DATABASE_URL"):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "literate_server.settings")
    os.environ["LITERATE_ENV"] = "dev"  # a shell exporting staging or production must not leak in
    # pytest-django configured itself before this conftest was read; set Django up now.
    django.setup()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "postgres: needs Django set up on a Postgres database")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip the tests marked ``postgres`` when no database is configured (`make test` sets one)."""
    if os.environ.get("DATABASE_URL"):
        return
    skip = pytest.mark.skip(
        reason="DATABASE_URL is not set: run `make test`, which starts Postgres"
    )
    for item in items:
        if item.get_closest_marker("postgres") is not None:
            item.add_marker(skip)
