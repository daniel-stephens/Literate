"""Logins (H12-1): every API route behind a session, log-in and log-out, CSRF on writes, and the
``adduser`` command."""

from __future__ import annotations

import io
import re
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command

from literate_server.auth import CSRF_FAILED, NOT_LOGGED_IN, WRONG_LOGIN
from tests.api.backends import ApiBackend, ApiClient
from tests.api.test_route_table import _server_routes

pytestmark = pytest.mark.postgres

OPEN = {("GET", "/health"), ("POST", "/auth/login")}
"""The only routes a request without a session may reach."""
PASSWORD = "a long enough pass phrase"


def test_without_a_session_every_route_but_health_and_log_in_answers_401(
    backend: ApiBackend,
) -> None:
    client = backend.client(login=False)
    routes = list(_server_routes())  # health, log-in and every module of ROUTE_MODULES
    assert len(routes) > 50 and set(routes) >= OPEN
    for method, path in routes:
        if (method, path) in OPEN:
            continue
        url = re.sub(r"\{[^}]+\}", "x", path).lstrip("/")
        answer = client.request(method, url, json={})
        assert answer.status_code == 401, (method, path, answer.status_code, answer.text)
        assert answer.json() == {"detail": NOT_LOGGED_IN}, (method, path)
    assert client.get("health").status_code == 200


def test_every_url_of_the_api_is_an_operation_behind_the_auth(backend: ApiBackend) -> None:
    """ninja also mounts plain views (its docs page and schema) that ``auth`` does not cover: the
    API's URL patterns must be exactly its operations', and those two must not be served."""
    from literate_server.api import api

    patterns = {re.sub(r"<[^>]+>", "x", str(p.pattern)) for p in api.urls[0]}
    operations = {re.sub(r"\{[^}]+\}", "x", path).lstrip("/") for _, path in _server_routes()}
    assert patterns == operations | {""}  # "": ninja's root, which always answers 404
    client = backend.client(login=False)
    for path in ("", "docs", "openapi.json"):
        assert client.get(path).status_code == 404, path


def test_the_event_stream_needs_a_session_and_works_with_one(backend: ApiBackend) -> None:
    backend.create("demo")
    assert backend.client(login=False).get("projects/demo/events?follow=false").status_code == 401
    answer = backend.client().get("projects/demo/events?follow=false")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/event-stream")
    assert "event: " in answer.text


def _user(backend: ApiBackend, username: str = "dana") -> Any:
    backend.database()
    model = get_user_model()
    model.objects.filter(username=username).delete()
    return model.objects.create_user(username, password=PASSWORD)


def _csrf(client: ApiClient) -> str:
    """Ask ``/auth/me`` for the CSRF cookie, as the web UI does before its log-in form."""
    answer = client.get("auth/me")
    assert answer.status_code == 401
    assert answer.json() == {"detail": NOT_LOGGED_IN}
    return client.cookies[settings.CSRF_COOKIE_NAME]


def _log_in(client: ApiClient, password: str = PASSWORD) -> Any:
    token = _csrf(client)
    return client.post(
        "auth/login",
        json={"username": "dana", "password": password},
        headers={"X-CSRFToken": token},
    )


def test_a_right_password_starts_a_session_and_log_out_ends_it(backend: ApiBackend) -> None:
    _user(backend)
    client = backend.client(login=False)
    answer = _log_in(client)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"username": "dana", "admin": False}
    cookie = answer.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    assert client.get("auth/me").json() == {"username": "dana", "admin": False}
    assert client.get("projects").status_code == 200

    token = client.cookies[settings.CSRF_COOKIE_NAME]  # a new one since logging in
    assert client.post("auth/logout", headers={"X-CSRFToken": token}).status_code == 200
    assert client.get("projects").status_code == 401
    assert client.get("auth/me").status_code == 401


def test_a_wrong_password_answers_401_and_starts_no_session(backend: ApiBackend) -> None:
    _user(backend)
    client = backend.client(login=False)
    answer = _log_in(client, "not the password at all")
    assert answer.status_code == 401
    assert answer.json() == {"detail": WRONG_LOGIN}
    assert settings.SESSION_COOKIE_NAME not in client.cookies
    assert client.get("projects").status_code == 401


def test_log_in_needs_the_csrf_token(backend: ApiBackend) -> None:
    _user(backend)
    client = backend.client(login=False)
    _csrf(client)
    answer = client.post("auth/login", json={"username": "dana", "password": PASSWORD})
    assert answer.status_code == 403
    assert answer.json() == {"detail": CSRF_FAILED}
    assert client.get("projects").status_code == 401


def test_a_write_with_a_session_but_without_the_csrf_token_is_refused(
    backend: ApiBackend,
) -> None:
    client = backend.client()
    assert client.get("projects").status_code == 200  # logged in
    body = {"slug": "demo", "name": "Demo", "review_type": "scoping"}
    refused = client.post("projects", json=body, headers={"X-CSRFToken": ""})
    assert refused.status_code == 403
    assert refused.json() == {"detail": CSRF_FAILED}
    wrong = client.post("projects", json=body, headers={"X-CSRFToken": "x" * 32})
    assert wrong.status_code == 403
    assert client.get("projects").json() == {
        "projects": [],
        "attempt_of": {},
    }  # nothing was written
    assert client.post("projects", json=body).status_code == 201  # with the token


def test_adduser_creates_a_user_who_can_log_in(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend.database()
    get_user_model().objects.filter(username="dana").delete()
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    out = io.StringIO()
    call_command("adduser", "dana", "--password-stdin", stdout=out)
    assert out.getvalue().strip() == "Created user 'dana'."
    assert PASSWORD not in out.getvalue()
    user = get_user_model().objects.get(username="dana")
    assert user.check_password(PASSWORD) and not user.is_superuser
    assert _log_in(backend.client(login=False)).status_code == 200

    with pytest.raises(CommandError, match="already exists"):
        call_command("adduser", "dana", "--password-stdin")


def test_adduser_reads_the_environment_and_refuses_a_weak_password(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend.database()
    model = get_user_model()
    model.objects.filter(username__in=["ada", "bob"]).delete()
    monkeypatch.setenv("LITERATE_NEW_PASSWORD", PASSWORD)
    call_command("adduser", "ada", "--admin", stdout=io.StringIO())
    assert model.objects.get(username="ada").is_superuser

    monkeypatch.setenv("LITERATE_NEW_PASSWORD", "short")
    with pytest.raises(CommandError, match="the password is refused"):
        call_command("adduser", "bob")
    assert not model.objects.filter(username="bob").exists()

    monkeypatch.delenv("LITERATE_NEW_PASSWORD")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(CommandError, match="no password"):
        call_command("adduser", "bob")


@pytest.mark.parametrize(
    ("username", "email"),
    [("dana smith", ""), ("d" * 151, ""), ("dana", "not an email")],
)
def test_adduser_refuses_a_name_or_email_django_would_refuse(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch, username: str, email: str
) -> None:
    backend.database()
    monkeypatch.setenv("LITERATE_NEW_PASSWORD", PASSWORD)
    get_user_model().objects.filter(username="dana").delete()
    with pytest.raises(CommandError, match="the user is refused"):
        call_command("adduser", username, "--email", email)
    assert not get_user_model().objects.filter(username__startswith="d").exists()


def test_adduser_normalises_the_name(backend: ApiBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    backend.database()
    monkeypatch.setenv("LITERATE_NEW_PASSWORD", PASSWORD)
    get_user_model().objects.filter(username="Ånne").delete()
    call_command("adduser", "A\u030anne", stdout=io.StringIO())  # A + combining ring
    assert get_user_model().objects.filter(username="\u00c5nne").exists()  # NFKC: one character
