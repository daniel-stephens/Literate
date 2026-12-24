"""The Django app that owns the ``model_connections`` table."""

from django.apps import AppConfig


class ConnectionsConfig(AppConfig):
    """The ``connections`` app: a person's own model connections (H13-6a)."""

    name = "literate_server.connections"
    label = "connections"
    default_auto_field = "django.db.models.BigAutoField"
