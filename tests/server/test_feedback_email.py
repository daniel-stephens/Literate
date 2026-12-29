"""Each feedback note emailed to the admin (#989): one email per note, none when no one is to be
emailed, retries on a failed send, and a failure never costs the note or the request."""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings

from literate_server.celery import app
from literate_server.feedback import mail as feedback_mail
from literate_server.feedback.models import Feedback
from tests.api.backends import TEST_USER, ApiBackend
from tests.server.test_feedback import SENT, people  # noqa: F401  (the fixture)

pytestmark = pytest.mark.postgres

ADMINS = ("admin@example.org", "second@example.org")
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture
def eager() -> Iterator[None]:
    """Run the task in this process, as the worker would."""
    before = app.conf.task_always_eager
    app.conf.task_always_eager = True
    try:
        yield
    finally:
        app.conf.task_always_eager = before


def _send(backend: ApiBackend, capture: Any, **body: str) -> Any:
    with capture(execute=True):  # the task is sent when the save commits
        return backend.client().post("feedback", json={**SENT, **body})


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_one_email_per_note_with_who_where_when_and_the_link(
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
) -> None:
    get_user_model().objects.filter(username=TEST_USER).update(email="dana@example.org")
    sent = _send(backend, django_capture_on_commit_callbacks)
    assert sent.status_code == 201, sent.text
    row = Feedback.objects.get(pk=sent.json()["id"])
    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == list(ADMINS)
    assert email.reply_to == ["dana@example.org"]  # the author's own address, to answer them
    assert TEST_USER in email.subject and "problem" in email.subject
    for part in (
        TEST_USER,
        "Project: demo",
        "Page: /",
        f"{row.created:%Y-%m-%d %H:%M} UTC",
        "The filter page froze",
        f"/admin/feedback/feedback/{row.pk}/change/",
    ):
        assert part in email.body, part
    assert "http://" in email.body or "https://" in email.body  # a link that opens as it is


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_no_reply_to_when_the_account_has_no_email(
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
) -> None:
    get_user_model().objects.filter(username=TEST_USER).update(email="")
    _send(backend, django_capture_on_commit_callbacks)
    assert mail.outbox[0].reply_to == []


@override_settings(LITERATE_FEEDBACK_EMAIL=(), EMAIL_BACKEND=LOCMEM)
def test_no_email_and_no_task_when_no_one_is_to_be_emailed(
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[Any] = []
    monkeypatch.setattr(feedback_mail.email_feedback, "delay", lambda *a: queued.append(a))
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        sent = backend.client().post("feedback", json=SENT)
    assert sent.status_code == 201
    assert (mail.outbox, queued, callbacks) == ([], [], [])


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_a_failed_send_is_retried_and_then_sent(
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real = feedback_mail.EmailMessage.send
    tries: list[int] = []

    def flaky(self: Any, fail_silently: bool = False) -> int:
        tries.append(1)
        if len(tries) < 3:
            raise smtplib.SMTPServerDisconnected("the password was hunter2")
        return real(self, fail_silently)

    monkeypatch.setattr(feedback_mail.EmailMessage, "send", flaky)
    caplog.set_level(logging.INFO, logger="literate_server.feedback.mail")
    sent = _send(backend, django_capture_on_commit_callbacks)
    assert sent.status_code == 201
    assert len(tries) == 3 and len(mail.outbox) == 1
    lines = [r.getMessage() for r in caplog.records]
    assert sum("email failed (SMTPServerDisconnected), try" in line for line in lines) == 2
    assert not [line for line in lines if "hunter2" in line or "admin@example.org" in line]
    assert not [line for line in lines if "The filter page froze" in line]


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_a_send_that_keeps_failing_gives_up_and_keeps_the_note(
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tries: list[int] = []

    def down(self: Any, fail_silently: bool = False) -> int:
        tries.append(1)
        raise smtplib.SMTPResponseException(454, b"Throttling failure")

    monkeypatch.setattr(feedback_mail.EmailMessage, "send", down)
    sent = _send(backend, django_capture_on_commit_callbacks)
    assert sent.status_code == 201
    assert Feedback.objects.filter(pk=sent.json()["id"]).exists()
    assert len(tries) == feedback_mail.MAX_RETRIES + 1 and mail.outbox == []
    assert any(
        "not emailed after 5 tries (SMTPResponseException 454)" in r.getMessage()
        for r in caplog.records
    )


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_a_broker_that_cannot_take_the_task_keeps_the_note(
    backend: ApiBackend,
    people: None,  # noqa: F811
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refused(*args: Any) -> None:
        raise ConnectionError("redis://:secret@redis:6379/0 refused")

    monkeypatch.setattr(feedback_mail.email_feedback, "delay", refused)
    sent = _send(backend, django_capture_on_commit_callbacks)
    assert sent.status_code == 201
    assert Feedback.objects.filter(pk=sent.json()["id"]).exists()
    lines = [r.getMessage() for r in caplog.records]
    assert any("could not be queued (ConnectionError)" in line for line in lines)
    assert not [line for line in lines if "secret" in line]


def test_the_link_is_the_notes_admin_page() -> None:
    from django.urls import reverse

    page = reverse("admin:feedback_feedback_change", args=[7], urlconf="literate_server.urls")
    assert feedback_mail.ADMIN_PAGE.format(pk=7) == page


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_the_retries_back_off_1_2_4_and_8_minutes(  # eager Celery ignores countdown: read it
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down(self: Any, fail_silently: bool = False) -> int:
        raise smtplib.SMTPServerDisconnected("gone")

    real = feedback_mail.email_feedback.retry
    delays: list[int] = []

    def retry(*args: Any, countdown: int, **kwargs: Any) -> Any:
        delays.append(countdown)
        return real(*args, countdown=countdown, **kwargs)

    monkeypatch.setattr(feedback_mail.EmailMessage, "send", down)
    monkeypatch.setattr(feedback_mail.email_feedback, "retry", retry)
    _send(backend, django_capture_on_commit_callbacks)
    assert delays == [60, 120, 240, 480]


@override_settings(LITERATE_FEEDBACK_EMAIL=ADMINS, EMAIL_BACKEND=LOCMEM)
def test_a_database_blip_in_the_worker_is_retried(
    backend: ApiBackend,
    people: None,  # noqa: F811
    eager: None,
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import OperationalError

    real = feedback_mail.Feedback.objects.select_related
    calls: list[int] = []

    def select_related(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("server closed the connection unexpectedly")
        return real(*args)

    monkeypatch.setattr(feedback_mail.Feedback.objects, "select_related", select_related)
    _send(backend, django_capture_on_commit_callbacks)
    assert len(calls) == 2 and len(mail.outbox) == 1
