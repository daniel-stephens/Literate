"""Each feedback note emailed to the server's admin (#989).

When a note is saved, :func:`queue_feedback_email` sends :func:`email_feedback` to the worker once
the save has committed. The task sends one plain-text email to the addresses in
``LITERATE_FEEDBACK_EMAIL``, from ``DEFAULT_FROM_EMAIL``, with Reply-To set to the author's own
email when their account has one. A failed send is retried with backoff and logged. Nothing here
can fail the save or the request: the note is in the ``feedback`` table either way.

The logs name the note by id and a failure by its type and SMTP code. They never hold the
addresses, the note's text, the SMTP password or the broker's URL.
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction

from literate_server.celery import app
from literate_server.feedback.models import Feedback

log = logging.getLogger(__name__)

MAX_RETRIES = 4
"""Tries after the first: 1, 2, 4 and 8 minutes later (doubling from :data:`RETRY_BASE_SECONDS`)."""
RETRY_BASE_SECONDS = 60
ADMIN_PAGE = "/admin/feedback/feedback/{pk}/change/"
"""A note's page in the admin (``literate_server.urls`` mounts the admin at ``/admin/``)."""


def recipients() -> list[str]:
    """Who feedback is emailed to; empty when ``LITERATE_FEEDBACK_EMAIL`` is unset."""
    return list(getattr(settings, "LITERATE_FEEDBACK_EMAIL", ()))


def feedback_email(row: Feedback, link: str) -> EmailMessage:
    """The email for note ``row``: who sent it, from where and when, the note, and ``link``, its
    admin page."""
    username = row.user.get_username()
    where = f"project {row.project}" if row.project else "no project"
    body = "\n".join(
        [
            f"{username} sent feedback ({row.kind}).",
            "",
            f"Project: {row.project or '—'}",
            f"Page: {row.page or '—'}",
            f"Time: {row.created:%Y-%m-%d %H:%M} UTC",
            "",
            row.text,
            "",
            f"Open it in the admin page: {link}",
        ]
    )
    own = (getattr(row.user, "email", "") or "").strip()
    return EmailMessage(
        subject=f"Literate feedback ({row.kind}) from {username}, {where}",
        body=body,
        to=recipients(),
        reply_to=[own] if own else None,
    )


def _reason(exc: BaseException) -> str:
    """A failure's type and SMTP code, never its text (an SMTP reply may echo the address)."""
    code = getattr(exc, "smtp_code", None)
    return type(exc).__name__ + (f" {code}" if code else "")


@app.task(bind=True, name="literate.email_feedback", max_retries=MAX_RETRIES)  # type: ignore[untyped-decorator]
def email_feedback(self: Any, pk: int, link: str) -> None:
    """Email note ``pk``; a failed send is tried again later, up to :data:`MAX_RETRIES` times."""
    if not recipients():
        return
    try:  # the lookup too: a database blip in the worker is retried like a failed send
        row = Feedback.objects.select_related("user").filter(pk=pk).first()
        if row is None:
            log.warning("feedback %s: not emailed, the note is gone", pk)
            return
        feedback_email(row, link).send()
    except Exception as exc:  # SMTP, network and database errors: retry, then give up with a log
        tries = self.request.retries + 1
        if self.request.retries >= MAX_RETRIES:
            log.error("feedback %s: not emailed after %d tries (%s)", pk, tries, _reason(exc))
            return
        log.warning("feedback %s: email failed (%s), try %d; trying again", pk, _reason(exc), tries)
        raise self.retry(countdown=RETRY_BASE_SECONDS * 2**self.request.retries) from None
    log.info("feedback %s: emailed to the admin", pk)


def queue_feedback_email(row: Feedback, link: str) -> None:
    """Send :func:`email_feedback` for ``row`` once the transaction that saved it commits; nothing
    when no one is to be emailed. A broker that cannot take the task is logged, not raised."""
    if not recipients():
        return
    pk = row.pk

    def send() -> None:
        try:
            email_feedback.delay(pk, link)
        except Exception as exc:  # the broker is down: the note is saved; say so in the log
            log.error(
                "feedback %s: not emailed, the task could not be queued (%s)", pk, _reason(exc)
            )

    transaction.on_commit(send)
