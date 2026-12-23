"""``python -m literate_server adduser <username>``: create a user who can log in (H12-1).

There is no sign-up page: an admin creates each account on the server. The password is read from
standard input with ``--password-stdin`` (one line), else from ``LITERATE_NEW_PASSWORD``, else
asked for twice at the terminal; it is never echoed or printed. Django's password rules apply.
"""

from __future__ import annotations

import getpass
import os
import sys
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser

from literate.core.decisions import is_person
from literate_server.activity.record import record

PASSWORD_ENV = "LITERATE_NEW_PASSWORD"


class Command(BaseCommand):
    """Create one user, without a prompt when the password comes from stdin or the environment."""

    help = "Create a user who can log in to the web UI (no sign-up page; H12-1)."

    def add_arguments(self, parser: CommandParser) -> None:
        """``username``, ``--password-stdin``, ``--email``, ``--admin``."""
        parser.add_argument("username")
        parser.add_argument(
            "--password-stdin",
            action="store_true",
            help=f"read the password from the first line of standard input (else {PASSWORD_ENV},"
            " else a prompt)",
        )
        parser.add_argument("--email", default="")
        parser.add_argument(
            "--admin", action="store_true", help="a superuser (staff, every permission)"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Create the user; a taken name or a weak password stops with a message and exit 1."""
        model = get_user_model()
        username = model.normalize_username(options["username"].strip())  # as create_user does
        if not username:
            raise CommandError("the username is empty")
        if not is_person(username):  # the server records the username as `by` (H12-3)
            raise CommandError(
                f"{username!r} is kept for the agents and the CLI: choose a person's name"
            )
        if model.objects.filter(username=username).exists():
            raise CommandError(
                f"a user named {username!r} already exists"
                " (`python -m literate_server changepassword` sets a new password)"
            )
        admin = bool(options["admin"])
        email = model.objects.normalize_email(options["email"])  # type: ignore[attr-defined]
        user = model(username=username, email=email, is_staff=admin, is_superuser=admin)
        try:  # Django's username rules (letters, digits and @.+-_; 150 characters) and the email's
            user.clean_fields(exclude=["password"])
        except ValidationError as exc:
            raise CommandError("the user is refused: " + " ".join(exc.messages)) from None
        password = self._password(options["password_stdin"])
        try:
            validate_password(password, user)
        except ValidationError as exc:
            raise CommandError("the password is refused: " + " ".join(exc.messages)) from None
        user.set_password(password)
        user.save()
        record("adduser", username=username, route=f"adduser {username}" + (" --admin" * admin))
        kind = "admin user" if admin else "user"
        self.stdout.write(f"Created {kind} {username!r}.")

    def _password(self, from_stdin: bool) -> str:
        if from_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        elif os.environ.get(PASSWORD_ENV):
            password = os.environ[PASSWORD_ENV]
        elif sys.stdin.isatty():
            password = getpass.getpass("Password: ")
            if getpass.getpass("Password (again): ") != password:
                raise CommandError("the two passwords differ")
        else:
            raise CommandError(
                f"no password: pass --password-stdin, set {PASSWORD_ENV}, or run at a terminal"
            )
        if not password:
            raise CommandError("the password is empty")
        return password
