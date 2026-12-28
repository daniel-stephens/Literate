"""Fixtures shared by every test."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import django
import pytest

from literate.connectors import arxiv, base

pytest_plugins = ("tests.api.backends",)  # the `backend` fixture: the API suite on Django

if os.environ.get("DATABASE_URL"):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "literate_server.settings")
    os.environ["LITERATE_ENV"] = "dev"  # a shell exporting staging or production must not leak in
    # pytest-django configured itself before this conftest was read; set Django up now.
    django.setup()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "arxiv_pacing: keep arXiv's real pacing and backoff")
    config.addinivalue_line(
        "markers", "search_off: run with the connectors' LITERATE_SEARCH switch off (the default)"
    )
    config.addinivalue_line("markers", "blind_check: run with the blind check of H3-6 in force")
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


@pytest.fixture(autouse=True)
def _searching(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The connectors' switch is on for tests of the connectors and Scoping's pilot searches (they
    use recorded answers, never the network); a test marked ``search_off`` runs as the app does by
    default (H2-16a). Gather's search steps ignore it since they were taken out (#973); the
    connectors and this fixture go in #974."""
    if request.node.get_closest_marker("search_off") is None:
        monkeypatch.setenv(base.SEARCH_ENV, "on")
    else:
        monkeypatch.delenv(base.SEARCH_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_arxiv_pacing(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Replayed arXiv answers need no spacing; a test marked ``arxiv_pacing`` keeps it (with a
    fake clock). Every test starts with no request remembered, so no pacing carries over."""
    monkeypatch.setattr(base, "_LAST_REQUEST", {})
    if request.node.get_closest_marker("arxiv_pacing") is None:
        monkeypatch.setattr(arxiv, "MIN_INTERVAL", 0.0)
        monkeypatch.setattr(arxiv, "BACKOFF", 0.0)


@pytest.fixture(autouse=True)
def _blind_check(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The blind check (H3-6) needs 10 more labels before the agent screens past the sample; tests
    of screening itself run without it, and a test marked ``blind_check`` runs with it."""
    if request.node.get_closest_marker("blind_check") is not None:
        return
    from literate.core import dual, holdout
    from literate.core.holdout import CheckState
    from literate.stages import filter as filter_stage
    from literate.stages import guide_agent

    monkeypatch.setattr(
        filter_stage, "check_state", lambda store, sample: CheckState(status="none")
    )
    for module in (holdout, dual, guide_agent):  # no check pending: confirm, hidden verdicts, guide
        monkeypatch.setattr(module, "pending_check", lambda store: ())


@pytest.fixture(scope="session")
def django_db_setup(django_test_environment: None, django_db_blocker: Any) -> Iterator[None]:
    """The test database, always made (pytest-django makes it only when a collected test asks for
    ``db``, and the API tests of ``tests/api/backends.py`` ask for it while they run)."""
    from django.test.utils import setup_databases, teardown_databases

    with django_db_blocker.unblock():
        databases = setup_databases(verbosity=0, interactive=False, aliases={"default"})
    yield
    with django_db_blocker.unblock():
        teardown_databases(databases, verbosity=0)
