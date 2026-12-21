"""The Postgres store (H10-3, #478): the store suite, and what the suite cannot see (the bytes on
the file volume, the migrations)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.store import CorruptProjectError
from literate.core.store_api import Store
from tests.core.store_suite import StoreSuite

pytestmark = pytest.mark.postgres

LATER = {
    "test_versions_count_from_one_per_kind",
    "test_version_info",
    "test_every_log_reads_back_in_append_order",
    "test_append_refuses_a_wrong_or_invalid_record",
    "test_event_numbers_are_a_resumable_cursor",
    "test_layout_files",
}
"""Suite tests of the logs, the versions and the bundle layout, which H10-3b (#478) builds; strict,
so each fails until it passes."""


def _store_type() -> Any:
    # imported here: the models need Django set up, which conftest does only with a DATABASE_URL
    from literate_server.store.postgres import PostgresStore

    return PostgresStore


class TestPostgresStore(StoreSuite):
    """The store suite on Postgres, each test in a transaction rolled back after it."""

    @pytest.fixture(autouse=True)
    def _later(self, request: pytest.FixtureRequest) -> None:
        if request.function.__name__ in LATER:
            request.applymarker(pytest.mark.xfail(raises=AttributeError, strict=True))

    @pytest.fixture
    def store_type(self, db: None) -> type[Store]:
        store_type: type[Store] = _store_type()
        return store_type


def test_location_names_the_database(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    assert store.location == "postgres:demo"


def test_bytes_live_on_the_volume_and_are_checked(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    store.add_file("a.pdf", b"one")
    store.add_file("b.pdf", b"one")  # the same bytes are kept once
    blobs = list((tmp_path / "demo" / "blobs").iterdir())
    assert len(blobs) == 1
    blobs[0].write_bytes(b"two")
    with pytest.raises(CorruptProjectError, match="hash"):
        store.read_file("a.pdf")
    blobs[0].unlink()
    with pytest.raises(CorruptProjectError, match="missing"):
        store.read_file("b.pdf")


def test_the_migrations_match_the_models(db: None) -> None:
    from django.core.management import call_command

    call_command("makemigrations", "--check", "--dry-run", verbosity=0)  # SystemExit on a change
