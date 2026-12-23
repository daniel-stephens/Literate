"""The Django app that owns the ``feedback`` table."""

from django.apps import AppConfig


class FeedbackConfig(AppConfig):
    """The ``feedback`` app: comments sent with the web UI's Feedback button (H12-5b)."""

    name = "literate_server.feedback"
    label = "feedback"
    default_auto_field = "django.db.models.BigAutoField"
