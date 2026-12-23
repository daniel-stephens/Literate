"""Usernames kept for the agents and the CLI (H12-5a): an account may not take one, because a
decision recorded under it would read as the machine's
(:func:`literate.core.decisions.is_person`)."""

from __future__ import annotations

from literate.core.decisions import is_person

RESERVED = "{username!r} is kept for the agents and the CLI: choose a person's name"


def refused(username: str) -> str | None:
    """Why ``username`` cannot name an account, or ``None`` when it can."""
    return None if is_person(username) else RESERVED.format(username=username)
