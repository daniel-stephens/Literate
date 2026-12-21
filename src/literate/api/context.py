"""What an H8 track's API router gets from the app (H8-0, contract C10).

Each track keeps its endpoints in its own module under ``literate.api`` with a
``router(ctx: ApiContext) -> APIRouter`` function, listed in :data:`ROUTER_MODULES`;
:func:`literate.api.app.create_app` includes them all. A track never edits another's endpoints.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from literate.core.flow import ProjectFlow
from literate.core.store import ProjectStore
from literate.core.store_api import Store

ROUTER_MODULES: tuple[str, ...] = (
    "literate.api.appraisal",  # H8-5
    "literate.api.fulltext",  # H8-3
    "literate.api.imports",  # H8-2
    "literate.api.dual",  # H8-4
    "literate.api.synthesis_plan",  # H8-6
    "literate.api.reporting",  # H8-13
)
"""Modules with a ``router(ctx)`` function; each H8 track adds its own line."""


@dataclass(frozen=True)
class ApiContext:
    """The app's shared helpers, as :func:`literate.api.app.create_app` built them."""

    root: Path
    """The projects folder."""
    locked: Callable[[str], AbstractContextManager[None]]
    """Hold a project's lock for a read that may repair ``project.yaml``."""
    writing: Callable[[str], AbstractContextManager[None]]
    """Hold a project's lock for a write; refuses while a job runs on the project."""
    flow: Callable[[str], ProjectFlow]
    """The project's flow (build it inside ``writing``)."""
    runtime_for: Callable[[Store, str | None, str | None], tuple[Any, Any, str | None]]
    """``(tracker, runtime, model)`` for an agent run: the request's choice, else the config's."""
    projects: Any
    """The app's job manager, for agent runs in the background."""

    def store(self, slug: str) -> Store:
        """Open the project ``slug`` (404 through the app's handler when it does not exist)."""
        return ProjectStore.open(self.root, slug)
