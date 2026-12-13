"""Read a git-ignored ``.env`` into the environment for ``literate serve`` (AGENTS.md §5, H8-13).

The file holds plain ``KEY=value`` lines, as ``make eval`` already sources it: blank lines and
``#`` comments are skipped, an ``export`` prefix is allowed, and a value in matching single or
double quotes loses them; anything else after ``=`` is the value, an inline ``# comment``
included. A variable already set in the environment wins, so a key exported in the shell is
never replaced by the file (``make eval`` sources the file as shell instead, so there the file
wins). Values are never printed or logged: only the names.
"""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from pathlib import Path

ENV_FILE = ".env"
"""The file ``literate serve`` reads from its working folder (``make web`` runs it at the root)."""

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def parse_env(text: str) -> dict[str, str]:
    """The ``KEY=value`` pairs of ``text``; a line that is not one is skipped."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not _NAME.fullmatch(name):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def load_env_file(path: Path, environ: MutableMapping[str, str]) -> list[str]:
    """Set each variable of the ``.env`` file at ``path`` that ``environ`` does not hold yet.

    Returns:
        The names set, sorted; empty when the file does not exist.

    Raises:
        OSError: the file exists but cannot be read.
    """
    if not path.is_file():
        return []
    added = []
    for name, value in parse_env(path.read_text(encoding="utf-8")).items():
        if (environ.get(name) or "").strip():
            continue
        environ[name] = value
        added.append(name)
    return sorted(added)
