"""The Django app that owns the ``activity`` table."""

from django.apps import AppConfig


class ActivityConfig(AppConfig):
    """The ``activity`` app: who did what on the server (H12-4b)."""

    name = "literate_server.activity"
    label = "activity"
    default_auto_field = "django.db.models.BigAutoField"
