"""``python -m literate_server activity [--user U] [--project P] [--since DATE] [--limit N]``:
print who did what, newest first (H12-4b). There is no Django admin site; this is how an admin
reads the record."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from literate_server.activity.record import rows


def _since(value: str) -> datetime:
    """A date (``2026-12-01``, from midnight UTC) or a date and time (ISO 8601, UTC if no zone)."""
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        raise CommandError(
            f"--since must be a date such as 2026-12-01 or 2026-12-01T09:30, not {value!r}"
        ) from None
    return found if found.tzinfo else timezone.make_aware(found, UTC)


class Command(BaseCommand):
    """Print the activity rows, one per line, newest first."""

    help = "Print who did what on the server, newest first (H12-4b)."

    def add_arguments(self, parser: CommandParser) -> None:
        """``--user``, ``--project``, ``--since``, ``--limit``."""
        parser.add_argument("--user", help="only this username")
        parser.add_argument("--project", help="only this project's slug")
        parser.add_argument("--since", type=_since, help="only from this date (UTC), YYYY-MM-DD")
        parser.add_argument("--limit", type=int, default=100, help="at most this many (100)")

    def handle(self, *args: Any, **options: Any) -> None:
        """Print the matching rows: time, user, address, kind, project, method route, status."""
        if options["limit"] < 1:
            raise CommandError("--limit must be at least 1")
        found = rows(
            username=options["user"],
            project=options["project"],
            since=options["since"],
            limit=options["limit"],
        )
        if not found:
            self.stdout.write("No activity matches.")
        for row in found:
            request = f"{row.method} {row.route}".strip()
            status = "" if row.status is None else str(row.status)
            fields = (row.username or "-", row.address or "-", row.kind, row.project or "-")
            line = "  ".join((row.at.strftime("%Y-%m-%d %H:%M:%S"), *fields, request, status))
            self.stdout.write(line.rstrip())
