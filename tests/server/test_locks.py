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


def _end_session(pid: int) -> None:
    """End the Postgres session ``pid`` from another connection, as a lost connection would;
    returns once the session is gone (the timeout makes ``pg_terminate_backend`` wait)."""
    ended: list[bool] = []

    def end() -> None:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])
                ended.append(bool(cursor.fetchone()[0]))
        finally:
            connections.close_all()

    thread = threading.Thread(target=end)
    thread.start()
    thread.join(timeout=10)
    assert ended == [True]


def test_a_release_that_fails_closes_the_session_which_frees_the_lock(
    transactional_db: None, caplog: pytest.LogCaptureFixture
) -> None:
    # #489 R2-3: the session is ended under the lock, so the unlock cannot be sent
    with caplog.at_level("ERROR", logger="literate_server.locks"), project_lock("demo"):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            pid = cursor.fetchone()[0]
        _end_session(pid)
    assert connection.connection is None  # closed, not left broken for the next request
    assert _free_elsewhere("demo")
    (logged,) = [r.getMessage() for r in caplog.records]
    assert logged.startswith("releasing the write lock of 'demo' failed: ")
    with connection.cursor() as cursor:  # the next use opens a new session, with a new lock
        cursor.execute("SELECT pg_backend_pid()")
        assert cursor.fetchone()[0] != pid
    with project_lock("demo"):
        assert not _free_elsewhere("demo")
    assert _free_elsewhere("demo")
