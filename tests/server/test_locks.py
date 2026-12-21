"""The project write lock is a session-level advisory lock, let go when the work ends (#485)."""

from __future__ import annotations

import threading

import pytest
from django.db import connection, connections

from literate_server.locks import LOCK_KEY, project_lock

pytestmark = pytest.mark.postgres


def _free_elsewhere(slug: str) -> bool:
    """Whether another session can take the project's lock now (it lets it go at once)."""
    found: list[bool] = []

    def probe() -> None:
        try:
            with connection.cursor() as cursor:
                key = f"{LOCK_KEY}:{slug}"
                cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", [key])
                found.append(bool(cursor.fetchone()[0]))
                if found[0]:
                    cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])
        finally:
            connections.close_all()

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(timeout=10)
    return found == [True]


def test_the_lock_is_held_in_the_block_and_let_go_after_on_the_same_connection(
    transactional_db: None,
) -> None:
    with project_lock("demo"):
        assert not _free_elsewhere("demo")
        assert _free_elsewhere("other")  # one project's lock leaves the others free
    assert _free_elsewhere("demo")  # this connection is still open: unlocked, not closed


def test_the_lock_is_let_go_when_the_block_raises(transactional_db: None) -> None:
    with pytest.raises(RuntimeError), project_lock("demo"):
        raise RuntimeError("the route failed")
    assert _free_elsewhere("demo")


def test_no_transaction_is_held_under_the_lock(transactional_db: None) -> None:
    with project_lock("demo"):
        assert connection.get_autocommit() and not connection.in_atomic_block
