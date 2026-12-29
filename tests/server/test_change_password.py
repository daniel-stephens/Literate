"""Changing one's own password (#994): ``POST /api/auth/password``."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model

from literate_server.activity.models import Activity
from literate_server.auth import CSRF_FAILED, NOT_LOGGED_IN, SAME_PASSWORD, WRONG_CURRENT
from tests.api.backends import ApiBackend, ApiClient
from tests.server.test_auth import PASSWORD, _log_in, _user
from tests.server.test_login_limits import FakeClock, clock  # noqa: F401

pytestmark = pytest.mark.postgres

NEW = "another quite long pass phrase"
WRONG = "not the password at all"


def _logged_in(backend: ApiBackend) -> ApiClient:
    client = backend.client(login=False)
    assert _log_in(client).status_code == 200
    return client


def _change(client: ApiClient, current: str = PASSWORD, new: str = NEW) -> Any:
    token = client.cookies[settings.CSRF_COOKIE_NAME]
    return client.post(
        "auth/password", json={"current": current, "new": new}, headers={"X-CSRFToken": token}
    )


def _has(password: str) -> bool:
    return bool(get_user_model().objects.get(username="dana").check_password(password))


def test_a_change_keeps_this_session_and_ends_the_others(backend: ApiBackend) -> None:
    _user(backend)
    here, elsewhere = _logged_in(backend), _logged_in(backend)
    assert elsewhere.get("projects").status_code == 200

    answer = _change(here)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {}
    assert here.get("auth/me").json() == {"username": "dana", "admin": False}
    assert elsewhere.get("projects").status_code == 401
    assert _has(NEW) and not _has(PASSWORD)
    # this session can still write, and the new password logs in
    assert _change(here, NEW, PASSWORD).status_code == 200
    assert _change(here, PASSWORD, NEW).status_code == 200
    assert _log_in(elsewhere, PASSWORD).status_code == 401
    assert _log_in(elsewhere, NEW).status_code == 200


def test_a_wrong_current_password_changes_nothing_and_counts_toward_the_limits(
    backend: ApiBackend,
    clock: FakeClock,  # noqa: F811
) -> None:
    _user(backend)
    client = _logged_in(backend)
    for _ in range(5):
        answer = _change(client, WRONG)
        assert answer.status_code == 400 and answer.json() == {"detail": WRONG_CURRENT}
    refused = _change(client)  # the right one too, until the window has passed
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == str(settings.LITERATE_LOGIN_WINDOW_SECONDS)
    assert refused.json()["detail"].startswith("Too many wrong passwords: try again in ")
    assert _log_in(backend.client(login=False)).status_code == 429  # one count with log-in's
    assert _has(PASSWORD)
    assert client.get("projects").status_code == 200  # still logged in

    clock.advance(settings.LITERATE_LOGIN_WINDOW_SECONDS)
    assert _change(client).status_code == 200


@pytest.mark.parametrize(
    ("new", "reason"),
    [
        ("short", "at least 12 characters"),
        ("password1234", "too common"),
        ("582940175639", "entirely numeric"),
        (PASSWORD, SAME_PASSWORD),
    ],
)
def test_a_weak_new_password_is_refused_with_the_reason(
    backend: ApiBackend, new: str, reason: str
) -> None:
    _user(backend)
    client = _logged_in(backend)
    answer = _change(client, new=new)
    assert answer.status_code == 400
    assert reason in answer.json()["detail"]
    assert _has(PASSWORD)


def test_a_change_needs_a_session_and_the_csrf_token(backend: ApiBackend) -> None:
    _user(backend)
    body = {"current": PASSWORD, "new": NEW}
    out = backend.client(login=False).post("auth/password", json=body)
    assert out.status_code == 401 and out.json() == {"detail": NOT_LOGGED_IN}
    client = _logged_in(backend)
    no_token = client.post("auth/password", json=body, headers={"X-CSRFToken": ""})
    assert no_token.status_code == 403 and no_token.json() == {"detail": CSRF_FAILED}
    assert _has(PASSWORD)


def test_the_change_is_recorded_and_no_password_is_kept_or_said(
    backend: ApiBackend, caplog: pytest.LogCaptureFixture
) -> None:
    _user(backend)
    client = _logged_in(backend)
    with caplog.at_level(logging.DEBUG):
        answers = [
            _change(client, WRONG),
            _change(client, new="short"),
            client.post(  # not the body the route takes
                "auth/password",
                json={"current": [PASSWORD], "new": NEW},
                headers={"X-CSRFToken": client.cookies[settings.CSRF_COOKIE_NAME]},
            ),
            _change(client),
        ]
    assert [a.status_code for a in answers] == [400, 400, 422, 200]
    rows = list(Activity.objects.filter(route="/auth/password").order_by("id"))
    assert [(r.username, r.kind, r.status) for r in rows] == [
        ("dana", "password-refused", 400),
        ("dana", "password-refused", 400),
        ("dana", "password-refused", 422),
        ("dana", "password-changed", 200),
    ]
    said = caplog.text + "".join(a.text for a in answers) + str(list(Activity.objects.values()))
    for password in (PASSWORD, NEW, WRONG):
        assert password not in said
