"""Name validation and path helpers for project folders (SPEC §3.1).

Everything that becomes part of a file name inside a project folder (project slugs, paper and
search run ids, upload file names) is validated here so that no caller can escape the folder with
``..`` or a path separator.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
FILENAME_PATTERN = re.compile(r"^[^\W_][\w.\- ]{0,199}$")  # \w is Unicode-aware for str patterns

PROJECTS_DIR_ENV = "LITERATE_PROJECTS_DIR"
DEFAULT_PROJECTS_DIR = "projects"


class InvalidNameError(ValueError):
    """A slug, id or file name does not match the allowed pattern."""


def validate_slug(slug: str) -> str:
    """Return ``slug`` if it matches ``[a-z0-9][a-z0-9-]{0,63}``, else raise
    :class:`InvalidNameError`."""
    if not isinstance(slug, str) or not SLUG_PATTERN.fullmatch(slug):
        raise InvalidNameError(f"invalid project slug {slug!r}: use [a-z0-9][a-z0-9-]{{0,63}}")
    return slug


def validate_id(value: str, what: str = "id") -> str:
    """Return ``value`` if it matches ``[A-Za-z0-9][A-Za-z0-9_-]{0,127}``, else raise.

    Args:
        value: The id to check (a paper id, a search run id, …).
        what: Noun used in the error message.
    """
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise InvalidNameError(f"invalid {what} {value!r}: use [A-Za-z0-9][A-Za-z0-9_-]{{0,127}}")
    return value


def validate_filename(name: str) -> str:
    """Return the NFC-normalised ``name`` if it is a safe single path component, else raise.

    Allowed: Unicode letters and digits, ``.``, ``_``, space and ``-``, at most 200 characters.
    The name must start with a letter or digit (so no hidden files), must not end with a space or
    a dot (Windows cannot create those), and must not contain ``..``. The returned name is
    NFC-normalised so that the same visible name always maps to the same file.
    """
    if not isinstance(name, str):
        raise InvalidNameError(f"invalid file name {name!r}")
    normalised = unicodedata.normalize("NFC", name)
    if not FILENAME_PATTERN.fullmatch(normalised) or ".." in normalised or normalised[-1] in " .":
        raise InvalidNameError(f"invalid file name {name!r}")
    return normalised


def projects_root() -> Path:
    """Folder that holds all projects: ``$LITERATE_PROJECTS_DIR`` or ``./projects``."""
    return Path(os.environ.get(PROJECTS_DIR_ENV) or DEFAULT_PROJECTS_DIR)
