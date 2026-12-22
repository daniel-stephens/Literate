"""The per-project write lock of the Django server: a Postgres advisory lock (SPEC §3.10).

The FastAPI app (removed in H10-6b) serialised writes to a project with an in-process
``threading.Lock``; the server may run several processes, so it takes a session-level
``pg_advisory_lock`` on the project instead, on the request's own connection, and releases it
when the route's work under it ends. The lock holds
no transaction: the store commits each write as it makes it, as the folder store does, so writes
made before an error are kept (an LLM call's cost and its ``agent.run`` event survive a failure)
and a job thread sees what the request wrote. If the release fails, the connection is closed,
which ends the session and so releases the lock; a dropped connection releases it the same way.
A write while a job of the project is queued or running is refused from the ``jobs`` table
(``CeleryJobs.refuse_if_busy``), which every web process reads.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

from django.db import DatabaseError, connection

from literate.api.context import JobManager
from literate.core.paths import validate_slug

log = logging.getLogger(__name__)

LOCK_KEY = "project-write"
"""The first part of the lock's key, ``project-write:<slug>``; the store's own per-table locks
are keyed by table name, so they never collide with it."""
_KEY = "hashtextextended(%s, 0)"


@contextmanager
def project_lock(slug: str) -> Iterator[None]:
    """Hold the project's advisory lock on this thread's connection until the block ends."""
    key = f"{LOCK_KEY}:{slug}"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT pg_advisory_lock({_KEY})", [key])
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SELECT pg_advisory_unlock({_KEY})", [key])
        except DatabaseError as exc:  # the session is broken: ending it releases the lock
            log.error("releasing the write lock of %r failed: %s", slug, exc)
            connection.close()


def advisory_locks(
    projects: JobManager,
) -> tuple[
    Callable[[str], AbstractContextManager[None]], Callable[[str], AbstractContextManager[None]]
]:
    """``(locked, writing)`` for an :class:`~literate.api.context.ApiContext`: hold the project's
    advisory lock for a read that may repair the project, or for a write (which is also refused
    while a run is in progress, and refused with 422 for a slug that cannot be a project)."""

    @contextmanager
    def locked(slug: str) -> Iterator[None]:
        with project_lock(slug):
            yield

    @contextmanager
    def writing(slug: str) -> Iterator[None]:
        validate_slug(slug)  # no lock is taken for a name that cannot be a project
        with project_lock(slug):
            projects.refuse_if_busy(slug)
            yield

    return locked, writing
