"""``python -m literate_server pruneactivity``: delete the activity rows older than
``LITERATE_ACTIVITY_DAYS`` (default 365) (H12-4b). Run it daily, from cron beside the backup."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from literate_server.activity.record import prune


class Command(BaseCommand):
    """Delete the rows past the retention setting and say how many."""

    help = "Delete activity rows older than LITERATE_ACTIVITY_DAYS (H12-4b)."

    def handle(self, *args: Any, **options: Any) -> None:
        """Prune and report."""
        deleted = prune()
        days = settings.LITERATE_ACTIVITY_DAYS
        self.stdout.write(f"Deleted {deleted} activity rows older than {days} days.")
