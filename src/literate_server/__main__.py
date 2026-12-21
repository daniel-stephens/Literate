"""``python -m literate_server <command>``: Django's management commands (manage.py)."""

import os
import sys

from django.core.management import execute_from_command_line


def main() -> None:
    """Run a Django management command with the server's settings."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "literate_server.settings")
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
