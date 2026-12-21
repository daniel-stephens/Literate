"""The per-project write lock of the Django server: a Postgres advisory lock (SPEC §3.10).

The FastAPI app serialised writes to a project with an in-process ``threading.Lock``; the server may
run several processes, so it takes ``pg_advisory_xact_lock`` on the project instead, inside a
transaction that lasts as long as the route's work under the lock. Two writes to one project wait
for each other; writes to two projects do not. The route's own writes are in that transaction, so a
route that fails under the lock writes nothing (the FastAPI app kept what it had written before the
error). A run in progress is still refused in-process (``Projects.refuse_if_busy``) until H10-5
moves runs to Celery.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

from django.db import transaction

from literate.api.context import Projects
from literate.core.paths import validate_slug
from literate_server.store.postgres import _lock

LOCK_KEY = "project-write"
"""The first part of the lock's key, ``project-write:<slug>``; the store's own per-table locks
are keyed by table name, so they never collide with it."""


def advisory_locks(
    projects: Projects,
) -> tuple[
    Callable[[str], AbstractContextManager[None]], Callable[[str], AbstractContextManager[None]]
]:
    """``(locked, writing)`` for an :class:`~literate.api.context.ApiContext`: hold the project's
    advisory lock for a read that may repair the project, or for a write (which is also refused
    while a run is in progress, and refused with 422 for a slug that cannot be a project)."""

    @contextmanager
    def locked(slug: str) -> Iterator[None]:
        with transaction.atomic():
            _lock(LOCK_KEY, slug)
            yield

    @contextmanager
    def writing(slug: str) -> Iterator[None]:
        validate_slug(slug)  # no lock is taken for a name that cannot be a project
        with locked(slug):
            projects.refuse_if_busy(slug)
            yield

    return locked, writing
