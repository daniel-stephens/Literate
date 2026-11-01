"""Method guides ("skills") the scoping agents read: how to ask and how to draft (H1-10).

The guides are Markdown files in this package so the method can be edited without touching code.
:func:`method_for` returns the guide for one use (``interview`` or ``drafting``) followed by the
framework for the project's review type (PCC for scoping, PICO or PECO for systematic, narrowed
PICO for rapid).
"""

from __future__ import annotations

from functools import cache
from importlib import resources
from typing import Literal

from literate.core.review_types import REVIEW_TYPES

Use = Literal["interview", "drafting"]
USES: tuple[str, ...] = ("interview", "drafting")


class SkillError(LookupError):
    """No such guide, use or review type."""


@cache
def load_skill(name: str) -> str:
    """The text of guide ``name`` (``interview``, ``drafting``, ``framework-<review type>``).

    Raises:
        SkillError: there is no guide of that name.
    """
    if not name.replace("-", "").isalnum():  # never a path
        raise SkillError(f"no skill named {name!r}")
    file = resources.files(__package__).joinpath(f"{name}.md")
    if not file.is_file():
        raise SkillError(f"no skill named {name!r}")
    return file.read_text(encoding="utf-8").strip()


def method_for(review_type: str, use: str) -> str:
    """The guide for ``use`` followed by the framework for ``review_type``.

    Raises:
        SkillError: ``use`` is not one of :data:`USES` or ``review_type`` is unknown.
    """
    if use not in USES:
        raise SkillError(f"no skill for {use!r}; expected one of {', '.join(USES)}")
    if review_type not in REVIEW_TYPES:
        raise SkillError(f"no framework for review type {review_type!r}")
    return f"{load_skill(use)}\n\n{load_skill('framework-' + review_type)}"
