"""The Django app that owns the store's tables."""

from django.apps import AppConfig


class StoreConfig(AppConfig):
    """The ``store`` app: the project tables of ``docs/port/models.md``."""

    name = "literate_server.store"
    label = "store"
    default_auto_field = "django.db.models.BigAutoField"
