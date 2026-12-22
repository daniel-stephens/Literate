"""GET /api/health checks the database with a SELECT 1 (SPEC §3.10)."""

from __future__ import annotations

import socket
from collections.abc import Iterator

import pytest
from django.db import connection
from django.test import Client
from pytest_django import DjangoDbBlocker

pytestmark = pytest.mark.postgres


def test_health_answers_ok_when_the_database_answers(client: Client, db: None) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


@pytest.fixture
def database_down(django_db_blocker: DjangoDbBlocker) -> Iterator[None]:
    """Point the connection at a port where nothing listens, as if Postgres had stopped."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    saved = dict(connection.settings_dict)
    with django_db_blocker.unblock():
        connection.close()
        connection.settings_dict.update(HOST="127.0.0.1", PORT=str(closed_port))
        try:
            yield
        finally:
            connection.close()
            connection.settings_dict.clear()
            connection.settings_dict.update(saved)


def test_health_answers_503_with_the_reason_when_the_database_is_down(
    client: Client, database_down: None
) -> None:
    response = client.get("/api/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error" and body["database"] == "unreachable"
    assert body["detail"].startswith("The database cannot be reached: ")
    assert len(body["detail"]) > len("The database cannot be reached: ")


def test_routes_live_under_api(client: Client, db: None) -> None:
    response = client.get("/health")  # a page of the web UI (literate_server.web), not the check
    assert not response.get("Content-Type", "").startswith("application/json")
