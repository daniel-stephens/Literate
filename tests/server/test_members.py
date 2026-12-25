"""Project members and roles (H12-2a): a person sees and changes only their projects, in one
check (``literate_server.members.Member``); an open event stream ends after log-out or removal;
the ``addmember`` command."""

from __future__ import annotations

import io
import re
import threading
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from ninja.errors import HttpError

from literate_server import members
from literate_server.store.models import ROLES, Membership
from tests.api.backends import TEST_USER, ApiBackend, ApiClient
from tests.api.test_route_table import _server_routes

pytestmark = pytest.mark.postgres

NEW = {"slug": "demo", "name": "Demo", "review_type": "scoping"}


def _client(backend: ApiBackend, username: str, *, admin: bool = False) -> ApiClient:
    backend.database()
    model = get_user_model()
    user, _ = model.objects.get_or_create(username=username)
    user.is_superuser = user.is_staff = admin
    user.save()
    client = backend.client(login=False)
    client.log_in(username)
    return client


def _role(slug: str, username: str) -> str | None:
    return members.role_of(get_user_model().objects.get(username=username), slug)


def test_creating_a_project_makes_the_caller_its_owner(backend: ApiBackend) -> None:
    client = _client(backend, "ana")
    assert client.post("projects", json=NEW).status_code == 201
    assert _role("demo", "ana") == "owner"
    assert list(Membership.objects.values_list("user__username", "role")) == [("ana", "owner")]
    assert client.get("projects").json() == {"projects": ["demo"], "attempt_of": {}}


def test_another_person_does_not_see_the_project_and_gets_404(backend: ApiBackend) -> None:
    ana, ben = _client(backend, "ana"), _client(backend, "ben")
    assert ana.post("projects", json=NEW).status_code == 201
    assert ben.get("projects").json() == {"projects": [], "attempt_of": {}}
    missing = ben.get("projects/ghost")
    for answer in (ben.get("projects/demo"), ben.get("projects/demo/events?follow=false")):
        assert answer.status_code == 404
        assert answer.json() == {"detail": "no project 'demo'"}
    assert missing.status_code == 404  # the same answer as a project that does not exist
    refused = ben.post("projects/demo/checkpoints/project/approve", json={"by": "ben"})
    assert refused.status_code == 404
    assert ana.get("projects/demo").status_code == 200


def test_a_read_only_member_reads_but_cannot_write(backend: ApiBackend) -> None:
    backend.create("demo")
    backend.own("demo", "rita", members.READ_ONLY)
    rita = _client(backend, "rita")
    assert rita.get("projects").json() == {"projects": ["demo"], "attempt_of": {}}
    assert rita.get("projects/demo").status_code == 200
    assert rita.get("projects/demo/events?follow=false").status_code == 200
    refused = rita.post("projects/demo/checkpoints/project/approve", json={"by": "rita"})
    assert refused.status_code == 403
    assert refused.json() == {"detail": members.READ_ONLY_REFUSED}
    assert backend.open("demo").read("events")[-1].kind != "stage.approve"


def test_a_reviewer_can_approve_but_not_delete_the_project(backend: ApiBackend) -> None:
    backend.create("demo")
    backend.own("demo", "rex", members.REVIEWER)
    rex, owner = _client(backend, "rex"), backend.client()
    deleted: list[str] = []
    for client in (rex, owner):  # deleting the project is not built yet: a stand-in route
        client.add_route("DELETE", "/projects/{slug}", lambda slug: deleted.append(slug) or {})
    approved = rex.post("projects/demo/checkpoints/project/approve", json={"by": "rex"})
    assert approved.status_code == 200, approved.text
    refused = rex.delete("projects/demo")
    assert refused.status_code == 403
    assert refused.json() == {"detail": members.OWNER_REFUSED}
    assert deleted == []
    assert owner.delete("projects/demo").status_code == 200
    assert deleted == ["demo"]


def test_members_routes_are_for_owners_only() -> None:
    for method in ("POST", "PUT", "DELETE"):
        for route in ("/projects/{slug}/members", "/projects/{slug}/members/{username}"):
            assert members.allowed(members.REVIEWER, method, route) == 403
            assert members.allowed(members.OWNER, method, route) is None
    assert members.allowed(members.REVIEWER, "GET", "/projects/{slug}/members") is None
    assert members.allowed(members.READ_ONLY, "PUT", "/projects/{slug}/config") == 403
    assert members.allowed(None, "GET", "/projects/{slug}") == 404


def test_a_superuser_sees_every_project(backend: ApiBackend) -> None:
    backend.create("mine")
    backend.create("orphan")
    Membership.objects.filter(project__slug="orphan").delete()  # made before H12-2: no members
    admin = _client(backend, "root", admin=True)
    assert admin.get("projects").json() == {"projects": ["mine", "orphan"], "attempt_of": {}}
    assert admin.get("projects/orphan").status_code == 200
    tester = backend.client()
    assert tester.get("projects").json() == {"projects": ["mine"], "attempt_of": {}}
    assert tester.get("projects/orphan").status_code == 404


def test_every_project_route_goes_through_the_one_check(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Walk the route table: each ``/projects/{slug}`` route, whatever its method, answers what
    ``Member`` decides. A route declared with its own ``auth`` would skip it and fail here."""
    routes = [(m, p) for m, p in _server_routes() if p.startswith("/projects/{slug}")]
    assert len(routes) > 50
    seen: list[tuple[str, str]] = []

    def refuse(role: str | None, method: str, route: str) -> int:
        seen.append((method, route))
        raise HttpError(418, "checked")

    monkeypatch.setattr(members, "allowed", refuse)
    backend.create("demo")
    client = backend.client()
    for method, path in routes:
        url = re.sub(r"\{(?!slug)[^}]+\}", "x", path).replace("{slug}", "demo").lstrip("/")
        answer = client.request(method, url, json={})
        assert answer.status_code == 418, (method, path, answer.status_code, answer.text)
    assert sorted(seen) == sorted(routes)  # and the route Member saw is the one declared


class _Clock:
    """A clock a test moves, and a hook it runs on the stream's first poll."""

    def __init__(self, on_poll: Any) -> None:
        self.now = 0.0
        self._on_poll = on_poll

    def __call__(self) -> float:
        assert self.now < 20 * members.RECHECK_SECONDS, "the stream did not end"  # fail, not hang
        if self.now:  # the guard's first reading is at the request; later ones are polls
            worker = threading.Thread(target=self._on_poll)  # the poll runs on the event loop
            worker.start()
            worker.join()
        self.now += members.RECHECK_SECONDS
        return self.now


@pytest.mark.parametrize("gone", ["logged out", "removed"])
def test_an_open_event_stream_ends_after_log_out_or_removal(
    backend: ApiBackend, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    monkeypatch.setattr("literate.api.projects.POLL_SECONDS", 0)
    backend.create("demo")
    client = backend.client()
    client.get("projects")  # logged in

    def take_away() -> None:  # what log-out (the session's row deleted) or removal does
        if gone == "logged out":
            Session.objects.all().delete()
        else:
            Membership.objects.filter(user__username=TEST_USER).delete()

    clock = _Clock(take_away)
    monkeypatch.setattr("literate_server.routes.projects.stream_clock", clock)
    answer = client.get("projects/demo/events")  # followed: ends only when the guard says so
    assert answer.status_code == 200
    assert "event: " in answer.text  # the events already there went out first
    assert clock.now >= 2 * members.RECHECK_SECONDS  # re-checked on the clock, not by sleeping


def test_the_stream_guard_rechecks_only_after_the_interval(backend: ApiBackend) -> None:
    import asyncio

    backend.create("demo")
    client = backend.client()
    client.get("projects")
    key = client.cookies["sessionid"]
    request: Any = type("R", (), {"session": type("S", (), {"session_key": key})()})()
    now = [0.0]
    guard = members.StreamGuard(request, "demo", clock=lambda: now[0])
    now[0] = members.RECHECK_SECONDS
    assert asyncio.run(guard()) is True  # checked: a live session of a current member stays
    assert members.still_allowed(key, "demo") is True
    Membership.objects.all().delete()
    now[0] = 1.5 * members.RECHECK_SECONDS
    assert asyncio.run(guard()) is True  # within the interval of the last check: no check yet
    now[0] = 2 * members.RECHECK_SECONDS
    assert asyncio.run(guard()) is False
    assert members.still_allowed(None, "demo") is False


def test_the_role_names_match_the_model() -> None:
    assert (members.OWNER, members.REVIEWER, members.READ_ONLY) == ROLES


def test_addmember_gives_an_owner_to_a_project_without_members(backend: ApiBackend) -> None:
    backend.create("old")
    Membership.objects.all().delete()  # as a project made before H12-2
    get_user_model().objects.get_or_create(username="ana")
    out = io.StringIO()
    call_command("addmember", "old", "ana", "owner", stdout=out)
    assert out.getvalue().strip() == "ana is now owner of old."
    assert _role("old", "ana") == "owner"
    call_command("addmember", "old", "ana", "read-only", stdout=out)  # a new role replaces it
    assert _role("old", "ana") == "read-only"
    for args, message in [
        (("ghost", "ana", "owner"), "no project 'ghost'"),
        (("old", "nobody", "owner"), "no user named 'nobody'"),
        (("old", "ana", "boss"), "unknown role 'boss'"),
    ]:
        with pytest.raises(CommandError, match=message):
            call_command("addmember", *args, stdout=out)


def test_two_owners_stepping_down_at_once_cannot_both_pass(backend: ApiBackend) -> None:
    """#558: the owner check locks the owners' rows, so the second of two owners who step down
    at the same moment waits for the first and is then refused."""
    import time

    from django.db import connection, transaction

    backend.create("demo")
    backend.own("demo", "ana", members.OWNER)
    refused: dict[str, bool] = {}
    checked = threading.Event()

    blocked: list[bool] = []

    def waiting() -> bool:
        """Whether some connection is waiting for a lock."""
        with connection.cursor() as cursor:
            cursor.execute(
                # pg_locks is read afresh each time; pg_stat_activity is cached in a transaction
                "SELECT count(*) FROM pg_locks WHERE NOT granted"
            )
            return bool(cursor.fetchone()[0])

    def step_down(name: str, hold: bool) -> None:
        try:
            with transaction.atomic():
                last = members.leaves_no_owner("demo", name)
                if hold:  # the first keeps its transaction open until the second is waiting
                    checked.set()
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline and not waiting():
                        time.sleep(0.05)
                    blocked.append(waiting())
                if not last:
                    Membership.objects.filter(project__slug="demo", user__username=name).update(
                        role=members.REVIEWER
                    )
                refused[name] = last
        finally:
            connection.close()

    first = threading.Thread(target=step_down, args=(TEST_USER, True))
    first.start()
    assert checked.wait(10)
    second = threading.Thread(target=step_down, args=("ana", False))
    second.start()
    first.join(20)
    second.join(20)
    assert blocked == [True]  # the second really waited on the first's lock
    assert refused == {TEST_USER: False, "ana": True}
    owners = Membership.objects.filter(project__slug="demo", role=members.OWNER)
    assert [m.user.username for m in owners] == ["ana"]
