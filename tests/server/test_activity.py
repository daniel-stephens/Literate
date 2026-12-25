"""Who did what (H12-4b): writes, log-ins and admin commands are recorded in ``activity``; reads,
bodies and passwords never are; the ``activity`` command filters and ``pruneactivity`` keeps the
retention."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import override_settings

from literate_server.activity import record
from literate_server.activity.models import Activity
from tests.api.backends import TEST_USER, ApiBackend
from tests.server.test_auth import PASSWORD, _log_in, _user

pytestmark = pytest.mark.postgres


def _rows() -> list[tuple[str, str, str, str, str, int | None]]:
    return [
        (a.username, a.kind, a.project, a.method, a.route, a.status)
        for a in Activity.objects.order_by("id")
    ]


def _containing(text: str) -> int:
    """How many rows hold ``text`` in any column."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM activity WHERE activity::text LIKE %s", [f"%{text}%"])
        (count,) = cursor.fetchone()
    return int(count)


def test_a_write_records_the_user_route_and_status_and_a_read_does_not(
    backend: ApiBackend,
) -> None:
    client = backend.client()
    assert client.get("projects").status_code == 200
    body = {"slug": "demo", "name": "Demo", "review_type": "scoping"}
    assert client.post("projects", json=body).status_code == 201
    assert client.get("projects/demo").status_code == 200
    assert client.put("projects/nope/config", json={}).status_code == 404
    written = client.put("projects/demo/config", json={"secret": "body text"}).status_code
    assert _rows() == [
        (TEST_USER, "write", "", "POST", "/projects", 201),
        (TEST_USER, "write", "nope", "PUT", "/projects/{slug}/config", 404),
        (TEST_USER, "write", "demo", "PUT", "/projects/{slug}/config", written),
    ]
    assert set(Activity.objects.values_list("address", flat=True)) == {"testclient"}
    assert _containing("body text") == 0  # nor any part of a body


def test_a_write_without_a_session_is_recorded_without_a_user(backend: ApiBackend) -> None:
    answer = backend.client(login=False).post("projects", json={"slug": "demo"})
    assert answer.status_code == 401
    assert _rows() == [("", "write", "", "POST", "/projects", 401)]


def test_log_in_failure_refusal_success_and_log_out_are_recorded_without_the_password(
    backend: ApiBackend,
) -> None:
    _user(backend)
    client = backend.client(login=False)
    with override_settings(LITERATE_LOGIN_MAX_FAILURES=1):
        assert _log_in(client, password="wrong " + PASSWORD).status_code == 401
        assert _log_in(client).status_code == 429
    assert _log_in(client).status_code == 200
    token = client.cookies[settings.CSRF_COOKIE_NAME]  # a new one since logging in
    assert client.post("auth/logout", headers={"X-CSRFToken": token}).status_code == 200
    stranger = backend.client(login=False)
    assert stranger.post("auth/login", json={"username": PASSWORD, "password": "x"}).status_code
    assert _rows()[:4] == [
        ("dana", "login-failed", "", "POST", "/auth/login", 401),
        ("dana", "login-refused", "", "POST", "/auth/login", 429),
        ("dana", "login", "", "POST", "/auth/login", 200),
        ("dana", "logout", "", "POST", "/auth/logout", 200),
    ]
    assert _rows()[4][:2] == ("", "login-failed")  # a name with no account is not kept
    assert _containing(PASSWORD) == 0  # nowhere in any column of any row


def test_adduser_and_addmember_are_recorded(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend.create("demo")
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    call_command("adduser", "ada", "--admin", "--password-stdin", stdout=io.StringIO())
    call_command("addmember", "demo", "ada", "reviewer", stdout=io.StringIO())
    assert _rows() == [
        ("ada", "adduser", "", "", "adduser ada --admin", None),
        ("ada", "addmember", "demo", "", "addmember demo ada reviewer", None),
    ]
    assert _containing(PASSWORD) == 0


def test_rows_are_append_only(backend: ApiBackend) -> None:
    backend.database()
    record.record("write", username="dana")
    row = Activity.objects.get()
    row.kind = "changed"
    for change in (row.save, row.delete, Activity.objects.all().delete):
        with pytest.raises(PermissionError, match="append-only"):
            change()
    with pytest.raises(PermissionError, match="append-only"):
        Activity.objects.update(kind="changed")
    assert Activity.objects.get().kind == "write"


def _at(when: datetime, kind: str, username: str = "", project: str = "") -> None:
    Activity.objects.create(at=when, kind=kind, username=username, project=project)


NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def test_the_activity_command_filters_by_user_project_and_date(backend: ApiBackend) -> None:
    backend.database()
    _at(NOW - timedelta(days=30), "write", "dana", "demo")
    _at(NOW - timedelta(days=2), "write", "dana", "other")
    _at(NOW - timedelta(days=1), "login", "bob")
    _at(NOW, "write", "bob", "demo")

    def run(*args: str) -> list[str]:
        out = io.StringIO()
        call_command("activity", *args, stdout=out)
        return out.getvalue().splitlines()

    everything = run()
    assert [line[:10] for line in everything] == [
        "2026-12-23",
        "2026-12-22",
        "2026-12-21",
        "2026-11-23",
    ]
    assert len(run("--user", "dana")) == 2 and all(
        " dana " in line for line in run("--user", "dana")
    )
    assert [line[:10] for line in run("--project", "demo")] == ["2026-12-23", "2026-11-23"]
    assert len(run("--since", "2026-12-21")) == 3
    assert len(run("--user", "dana", "--since", "2026-12-21")) == 1
    assert len(run("--limit", "1")) == 1
    assert run("--user", "nobody") == ["No activity matches."]
    # the error paths (#558): a date that is not one, and a limit below 1
    with pytest.raises(CommandError, match="--since must be a date such as 2026-12-01"):
        run("--since", "last week")
    with pytest.raises(CommandError, match="--limit must be at least 1"):
        run("--limit", "0")
    assert len(run("--since", "2026-12-22T00:00")) == 2  # a time is taken too


def test_pruning_removes_only_rows_older_than_the_setting(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend.database()
    monkeypatch.setattr(record, "clock", lambda: NOW)
    _at(NOW - timedelta(days=10, seconds=1), "write", "old")
    _at(NOW - timedelta(days=10) + timedelta(seconds=1), "write", "young")
    _at(NOW, "write", "new")
    out = io.StringIO()
    with override_settings(LITERATE_ACTIVITY_DAYS=10):
        call_command("pruneactivity", stdout=out)
    assert out.getvalue().strip() == "Deleted 1 activity rows older than 10 days."
    assert sorted(Activity.objects.values_list("username", flat=True)) == ["new", "young"]


def test_a_failed_username_lookup_keeps_the_row_without_the_name(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.db import DatabaseError

    from literate_server.activity import record as activity_record

    def broken(*args: object, **kwargs: object) -> None:
        raise DatabaseError("connection lost")

    monkeypatch.setattr(activity_record, "get_user_model", broken)
    assert activity_record.known_username("ana") == ""
