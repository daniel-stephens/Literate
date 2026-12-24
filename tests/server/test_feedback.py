"""The Feedback button's route and its admin list (H12-5b): saved with the session's user, checked,
limited, read in the admin page, and in the activity record without its text."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

from literate_server.activity.models import Activity
from literate_server.feedback.models import Feedback
from literate_server.routes import feedback as route
from tests.api.backends import TEST_USER, ApiBackend
from tests.server.test_activity import _containing

pytestmark = pytest.mark.postgres

SENT = {"text": "  The filter page froze  ", "kind": "problem", "page": "/", "project": "demo"}


@pytest.fixture
def people(backend: ApiBackend) -> Iterator[None]:
    """Project ``demo`` owned by the test user, a superuser ``root`` and a person ``ben``; their
    feedback and the accounts are deleted after (a user with feedback cannot be deleted)."""
    backend.create("demo")
    model = get_user_model()
    model.objects.filter(username__in=["root", "ben"]).delete()  # users outlive other tests
    model.objects.create_superuser("root", password=None)
    model.objects.create_user("ben", password=None)
    yield
    Feedback.objects.all().delete()
    model.objects.filter(username__in=["root", "ben"]).delete()


def test_feedback_is_saved_with_the_sessions_user_not_the_bodys(
    backend: ApiBackend, people: None
) -> None:
    client = backend.client()
    sent = client.post("feedback", json={**SENT, "user": "ben", "page": "/data-use?x=1"})
    assert sent.status_code == 201, sent.text
    row = Feedback.objects.get(pk=sent.json()["id"])
    assert (row.user.username, row.text, row.kind, row.project, row.page, row.status) == (
        TEST_USER,
        "The filter page froze",
        "problem",
        "demo",
        "/data-use",
        "new",
    )
    outside = client.post("feedback", json={"text": "An idea", "kind": "idea"})
    assert outside.status_code == 201
    assert Feedback.objects.get(pk=outside.json()["id"]).project == ""


@pytest.mark.parametrize(
    "change",
    [
        {"text": "   "},
        {"text": "x" * 5001},
        {"kind": "complaint"},
        {"page": "/" + "p" * 500},
        {"text": "a\x00b"},
        {"text": "a\ud800b"},
        {"page": "/\x00"},
        {"project": "de\x00mo"},
    ],
)
def test_bad_feedback_gets_422(backend: ApiBackend, people: None, change: dict[str, str]) -> None:
    body = json.dumps({**SENT, **change})  # ASCII, so a lone surrogate travels as \\ud800
    answer = backend.client().post(
        "feedback", content=body, headers={"Content-Type": "application/json"}
    )
    assert answer.status_code == 422, answer.text
    assert not Feedback.objects.exists()


def test_the_longest_text_and_page_are_taken(backend: ApiBackend, people: None) -> None:
    long = {**SENT, "text": "x" * 5000, "page": "/" + "p" * 499}
    assert backend.client().post("feedback", json=long).status_code == 201
    query = {**SENT, "page": "/" + "p" * 499 + "?" + "q" * 600}  # the query string is dropped first
    assert backend.client().post("feedback", json=query).status_code == 201


def test_a_project_the_user_cannot_see_gets_404_and_a_superuser_sees_all(
    backend: ApiBackend, people: None
) -> None:
    for project in ("demo", "ghost"):
        answer = backend.client(user="ben").post("feedback", json={**SENT, "project": project})
        assert answer.status_code == 404
        assert answer.json() == {"detail": f"no project {project!r}"}
    for project in ("ghost", "x" * 300):  # a superuser cannot name a project that does not exist
        answer = backend.client(user="root").post("feedback", json={**SENT, "project": project})
        assert answer.status_code == 404
    assert backend.client(user="root").post("feedback", json=SENT).status_code == 201
    assert list(Feedback.objects.values_list("user__username", flat=True)) == ["root"]


def test_not_logged_in_gets_401(backend: ApiBackend, people: None) -> None:
    assert backend.client(login=False).post("feedback", json=SENT).status_code == 401


def test_the_21st_in_an_hour_gets_429_with_retry_after(
    backend: ApiBackend, people: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    monkeypatch.setattr(route, "clock", lambda: now)
    client = backend.client()
    for _ in range(route.PER_HOUR):
        assert client.post("feedback", json=SENT).status_code == 201
    refused = client.post("feedback", json=SENT)
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "3600"
    assert Feedback.objects.count() == route.PER_HOUR
    assert (
        backend.client(user="ben").post("feedback", json={**SENT, "project": ""}).status_code == 201
    )
    monkeypatch.setattr(route, "clock", lambda: now + timedelta(hours=1, seconds=1))
    assert client.post("feedback", json=SENT).status_code == 201


def test_the_activity_record_has_the_write_without_the_text(
    backend: ApiBackend, people: None
) -> None:
    secret = "unpublished-result-7731"
    assert backend.client().post("feedback", json={**SENT, "text": secret}).status_code == 201
    rows = Activity.objects.filter(route="/feedback").values_list("username", "kind", "status")
    assert list(rows) == [(TEST_USER, "write", 201)]
    assert _containing(secret) == 0


def _admin() -> Client:
    client = Client()
    client.force_login(get_user_model().objects.get(username="root"))
    return client


def test_the_admin_lists_and_filters_feedback_changes_only_its_status_and_adds_none(
    backend: ApiBackend, people: None
) -> None:
    client = backend.client()
    first = client.post("feedback", json={**SENT, "text": "Old problem in demo"}).json()["id"]
    client.post("feedback", json={"text": "A new idea elsewhere", "kind": "idea", "page": "/"})
    admin = _admin()
    listed = admin.get("/admin/feedback/feedback/")
    assert listed.status_code == 200
    page = listed.content.decode()
    assert page.index("A new idea elsewhere") < page.index("Old problem in demo")  # newest first
    for query, shown, hidden in (
        ("kind__exact=problem", "Old problem", "A new idea"),
        ("project=demo", "Old problem", "A new idea"),
        ("status__exact=new&kind__exact=idea", "A new idea", "Old problem"),
        ("q=elsewhere", "A new idea", "Old problem"),
        (f"q={TEST_USER}", "A new idea", "no such text"),
    ):
        found = admin.get(f"/admin/feedback/feedback/?{query}").content.decode()
        assert shown in found and hidden not in found, query

    changed = admin.post(
        f"/admin/feedback/feedback/{first}/change/",
        {"status": "done", "text": "rewritten", "kind": "other", "project": "", "page": "/x"},
    )
    assert changed.status_code == 302
    row = Feedback.objects.get(pk=first)
    assert (row.status, row.text, row.kind, row.project) == (
        "done",
        "Old problem in demo",
        "problem",
        "demo",
    )
    assert admin.get("/admin/feedback/feedback/add/").status_code == 403
    assert b"Old problem in demo" not in b"".join(
        r.encode() for r in Activity.objects.filter(kind="admin").values_list("route", flat=True)
    )

    deleted = admin.post(f"/admin/feedback/feedback/{first}/delete/", {"post": "yes"})
    assert deleted.status_code == 302 and not Feedback.objects.filter(pk=first).exists()


def test_a_user_with_feedback_cannot_be_deleted(backend: ApiBackend, people: None) -> None:
    from django.db.models import ProtectedError

    assert (
        backend.client(user="ben").post("feedback", json={**SENT, "project": ""}).status_code == 201
    )
    with pytest.raises(ProtectedError):
        get_user_model().objects.get(username="ben").delete()


def test_data_use_says_feedback_stays_on_the_server(backend: ApiBackend) -> None:
    from literate_server.routes.data_use import FEEDBACK

    facts = backend.client().get("data-use").json()
    assert facts["feedback"] == FEEDBACK and "not sent to a model provider" in FEEDBACK
    assert "backups" in FEEDBACK  # pg_dump of the whole database goes to S3 (scripts/backup.sh)
