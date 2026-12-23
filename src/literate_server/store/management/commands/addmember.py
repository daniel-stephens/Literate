"""``python -m literate_server addmember <slug> <username> <role>``: give a person a role in a
project (H12-2).

A project made before members existed has none and is seen only by superusers; this is how an
admin gives it an owner. Run again with another role to change it. Roles: ``owner``, ``reviewer``,
``read-only``.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from literate.core.store import ProjectNotFoundError
from literate_server.activity.record import record
from literate_server.members import add_member
from literate_server.store.models import ROLES


class Command(BaseCommand):
    """Add a member to a project, or change their role."""

    help = "Give a user a role (owner, reviewer, read-only) in a project (H12-2)."

    def add_arguments(self, parser: CommandParser) -> None:
        """``slug``, ``username``, ``role``."""
        parser.add_argument("slug")
        parser.add_argument("username")
        parser.add_argument("role", help=f"one of {', '.join(ROLES)}")

    def handle(self, *args: Any, **options: Any) -> None:
        """Add or change the membership; a missing project or user, or an unknown role, stops
        with a message and exit 1."""
        slug, username, role = options["slug"], options["username"], options["role"]
        if role not in ROLES:
            raise CommandError(f"unknown role {role!r}: one of {', '.join(ROLES)}")
        try:
            user = get_user_model().objects.get(username=username)
        except get_user_model().DoesNotExist:
            raise CommandError(
                f"no user named {username!r} (`python -m literate_server adduser` makes one)"
            ) from None
        try:
            add_member(slug, user, role)
        except ProjectNotFoundError as exc:
            raise CommandError(str(exc)) from None
        record(
            "addmember",
            username=username,
            project=slug,
            route=f"addmember {slug} {username} {role}",
        )
        self.stdout.write(f"{username} is now {role} of {slug}.")
