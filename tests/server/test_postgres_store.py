"""The Postgres store (H10-3, #478): the store suite, and what the suite cannot see (the bytes on
the file volume, the migrations)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from django.db import IntegrityError

from literate.core.models import SearchRun
from literate.core.store import CorruptProjectError, RecordExistsError, StoreError
from literate.core.store_api import Store
from tests.core.store_suite import StoreSuite, paper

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


def test_writing_the_right_bytes_repairs_a_damaged_blob(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    store.add_file("a.pdf", b"one")
    [blob] = (tmp_path / "demo" / "blobs").iterdir()
    blob.write_bytes(b"on")
    with pytest.raises(CorruptProjectError, match="hash"):
        store.open_file("a.pdf")
    store.add_file("a.pdf", b"one")
    assert store.read_file("a.pdf") == b"one"
    with store.open_file("a.pdf") as handle:
        assert handle.read() == b"one"  # checked, then handed over from the start


def _rows() -> Any:
    from literate_server.store import models

    return models


def test_a_stored_meta_that_does_not_validate_is_corrupt(db: None, tmp_path: Path) -> None:
    store_type = _store_type()
    store = store_type.create(tmp_path, "demo", "Demo", "scoping")
    project = _rows().Project.objects.get(slug="demo")
    good = dict(project.meta)
    for meta, message in [
        ({**good, "protocol_version": -1}, "not valid"),
        ({**good, "slug": "other"}, "names slug"),
        ({**good, "review_type": "umbrella"}, "review type"),
    ]:
        _rows().Project.objects.filter(pk=project.pk).update(meta=meta)
        with pytest.raises(CorruptProjectError, match=message):
            store_type.open(tmp_path, "demo")
        with pytest.raises(CorruptProjectError, match=message):
            store.update_meta(stage_status="drafting")


def test_stored_records_that_do_not_validate_are_corrupt(db: None, tmp_path: Path) -> None:
    from literate.core.models import PageText

    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    rows = _rows()
    store.write_paper(paper("p1"))
    rows.PaperRow.objects.update(record={"id": "p1"})
    with pytest.raises(CorruptProjectError, match="paper p1"):
        store.read_paper("p1")
    store.write_search_run(SearchRun(run_id="r1", database="arxiv", query="x"))
    rows.SearchRunRow.objects.update(record={"run_id": "r1", "hits": "many"})
    with pytest.raises(CorruptProjectError, match="search run r1"):
        store.read_search_run("r1")
    store.write_pages("p1", [PageText(page=1, text="x")])
    for raw, message in [(b"{}", "not a list"), (b'[{"page": "one"}]', "not a valid PageText")]:
        rows.PageTextRow.objects.update(**store._put(raw))
        with pytest.raises(CorruptProjectError, match=message):
            store.read_pages("p1")
    store.write_report_artifact("prisma.md", b"\xff")
    with pytest.raises(CorruptProjectError, match="UTF-8"):
        store.read_report_artifact("prisma.md")


def test_a_nul_is_refused_before_anything_is_written(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    refusals = [
        lambda: store.write_note("p1", "a\x00b"),
        lambda: store.write_paper(paper("p1", abstract="a\x00b")),
        lambda: store.write_search_run(SearchRun(run_id="r1", database="a", query="\x00")),
        lambda: store.create_search_run(SearchRun(run_id="r1", database="a", query="\x00")),
        lambda: store.write_config_text("runtime: \x00"),
        lambda: store.update_meta(name="a\x00b"),
        lambda: store.add_attachment("a.md", b"x", "a\x00b"),
    ]
    for refuse in refusals:
        with pytest.raises(StoreError, match="NUL character"):
            refuse()
    assert store.list_notes() == store.list_papers() == store.list_search_runs() == []
    assert store.read_config_text() is None and store.list_attachments() == []
    assert _store_type().open(tmp_path, "demo").meta.name == "Demo"
    with pytest.raises(StoreError, match="NUL character"):
        _store_type().create(tmp_path, "other", "a\x00b", "scoping")
    assert _store_type().list_projects(tmp_path) == ["demo"]


def test_only_a_duplicate_key_is_reported_as_existing(
    transactional_db: None, tmp_path: Path
) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    store.create_search_run(SearchRun(run_id="r1", database="a", query="x"))
    with pytest.raises(RecordExistsError):
        store.create_search_run(SearchRun(run_id="r1", database="a", query="y"))
    store._id = 10**9  # no such project: a foreign-key failure is not "exists"
    with pytest.raises(IntegrityError):
        store.create_search_run(SearchRun(run_id="r2", database="a", query="x"))
    with pytest.raises(IntegrityError):
        store.add_attachment("a.md", b"x", "text")
