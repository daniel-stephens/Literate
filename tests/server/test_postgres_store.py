"""The Postgres store (H10-3, #478): the whole store suite, and what the suite cannot see —
concurrent writers, the append-only trigger and the bytes on the file volume."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.db import DatabaseError, IntegrityError, connection, connections, transaction

from literate.core.attachments import add_attachment
from literate.core.models import Event, PageText, SearchRun
from literate.core.store import (
    CorruptProjectError,
    ProjectStore,
    RecordExistsError,
    StoreError,
)
from literate.core.store_api import Store
from tests.core.store_suite import StoreSuite, _one_of_each_log, paper

pytestmark = pytest.mark.postgres


def _store_type() -> Any:
    # imported here: the models need Django set up, which conftest does only with a DATABASE_URL
    from literate_server.store.postgres import PostgresStore

    return PostgresStore


class TestPostgresStore(StoreSuite):
    """The store suite on Postgres, each test in a transaction rolled back after it."""

    @pytest.fixture
    def store_type(self, db: None) -> type[Store]:
        store_type: type[Store] = _store_type()
        return store_type


def test_location_names_the_database(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    assert isinstance(store, Store) and store.location == "postgres:demo"


def test_concurrent_writers_get_gap_free_numbers(transactional_db: None, tmp_path: Path) -> None:
    store_type = _store_type()
    store_type.create(tmp_path, "demo", "Demo", "scoping")
    threads, each = 4, 15
    start = threading.Barrier(threads, timeout=30)
    versions: list[int] = []
    errors: list[BaseException] = []

    def write(thread: int) -> None:
        try:
            store = store_type.open(tmp_path, "demo")
            start.wait()
            for i in range(each):
                store.append("events", Event(kind=f"t{thread}", data={"i": i}))
                versions.append(store.write_version("brief", f"{thread}-{i}"))
        except BaseException as exc:
            errors.append(exc)
        finally:
            connections.close_all()  # this thread's connection; the test database is dropped later

    workers = [threading.Thread(target=write, args=(t,)) for t in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)
    assert not any(worker.is_alive() for worker in workers), "a writer hung"
    assert errors == []
    total = threads * each
    store = store_type.open(tmp_path, "demo")
    assert sorted(versions) == list(range(1, total + 1))  # no gap, no duplicate
    assert store.list_versions("brief") == list(range(1, total + 1))
    events = store.read_events_since(0)
    assert [n for n, _ in events] == list(range(1, total + 1))
    for thread in range(threads):  # each writer's records keep its order
        mine = [e.data["i"] for _, e in events if e.kind == f"t{thread}"]
        assert mine == list(range(each))


APPEND_ONLY = [
    "log_decisions",
    "log_answers",
    "log_chat",
    "log_events",
    "log_costs",
    "log_retrievals",
    "log_studies",
    "log_appraisals",
    "document_versions",
]


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_a_log_row_cannot_be_updated_or_deleted(db: None, tmp_path: Path, table: str) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    records = _one_of_each_log()
    for log, record in records.items():
        store.append(log, record)
    store.write_version("brief", "first")
    for sql in (f"UPDATE {table} SET project_id = project_id", f"DELETE FROM {table}"):
        with (
            pytest.raises(DatabaseError, match="append-only"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql)
    assert store.read("decisions") == [records["decisions"]]
    assert store.read_version("brief", 1) == "first"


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


def test_a_bad_event_is_passed_over_by_the_stream_and_named_by_read(
    db: None, tmp_path: Path
) -> None:
    from literate_server.store.models import EventLog

    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    store.append("events", Event(kind="a"))
    EventLog.objects.create(project_id=store._id, seq=2, record={"bad": 1}, kind="?")
    store.append("events", Event(kind="c"))
    assert [(n, e.kind) for n, e in store.read_events_since(0)] == [(1, "a"), (3, "c")]
    assert store.last_event_number() == 3
    with pytest.raises(CorruptProjectError, match="events record 2"):
        store.read("events")


def _fill(store: Store, records: dict[str, Any]) -> None:
    """The same records in any store."""
    store.write_config_text("runtime: fake\n")
    store.write_version("protocol", "questions: []\n")
    store.write_version("report", "# Report é\n")
    for log, record in records["logs"].items():
        store.append(log, record)
    store.write_paper(records["paper"])
    store.write_pages("p1", [PageText(page=1, text="Abstract")])
    store.write_search_run(records["run"])
    store.write_note("p1", "Relevant.")
    store.add_file("Müller 2023.pdf", b"%PDF")
    store.add_attachment("aims.md", b"# aims", "aims")
    store.add_attachment("old.md", b"old", "old text")
    store.withdraw_attachment("old.md")
    store.write_report_artifact("prisma.md", "# PRISMA\n")
    store.write_report_artifact("availability.zip", b"PK\x03\x04")


def test_the_layout_matches_the_folder_store(db: None, tmp_path: Path) -> None:
    folder = ProjectStore.create(tmp_path / "folder", "demo", "Demo", "scoping")
    postgres = _store_type().create(tmp_path / "volume", "demo", "Demo", "scoping")
    records = {
        "logs": _one_of_each_log(),
        "paper": paper("p1", authors=["A"], year=2024),
        "run": SearchRun(run_id="r1", database="arxiv", query="llm", hits=1),
    }  # built once: each holds the time it was made
    _fill(folder, records)
    _fill(postgres, records)
    names = sorted(p.name for p in folder.path.iterdir())
    ours, theirs = dict(postgres.layout_files(names)), dict(folder.layout_files(names))
    assert [p for p, _ in postgres.layout_files(names)] == [
        p for p, _ in folder.layout_files(names)
    ]
    meta_ours, meta_theirs = (yaml.safe_load(d.pop("project.yaml")) for d in (ours, theirs))
    assert list(meta_ours) == list(meta_theirs)  # keys in model order
    assert {**meta_ours, "created": None} == {**meta_theirs, "created": None}
    assert ours == theirs
    for subset in (["files"], ["reports/prisma.md", "decisions.jsonl"], ["absent"]):
        assert postgres.layout_files(subset) == folder.layout_files(subset), subset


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


def test_a_report_artefact_is_opened_only_when_its_blob_is_whole(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    store.write_report_artifact("availability.zip", b"PK\x03\x04")
    [blob] = (tmp_path / "demo" / "blobs").iterdir()
    blob.write_bytes(b"PK")
    with pytest.raises(CorruptProjectError, match="artefact availability.zip.*hash"):
        store.open_report_artifact("availability.zip")
    blob.unlink()
    with pytest.raises(CorruptProjectError, match="artefact availability.zip.*missing"):
        store.open_report_artifact("availability.zip")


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
        store.append("events", Event(kind="x", data={"quote": "a\x00b"}))
    with pytest.raises(StoreError, match="NUL character"):
        store.write_version("brief", "a\x00b")
    assert store.read("events") == [] and store.list_versions("brief") == []
    with pytest.raises(StoreError, match="NUL character"):
        _store_type().create(tmp_path, "other", "a\x00b", "scoping")
    assert _store_type().list_projects(tmp_path) == ["demo"]


def test_nan_is_stored_as_null_and_a_lone_surrogate_is_refused(db: None, tmp_path: Path) -> None:
    """Records turn NaN and Infinity into null, as the folder store writes them; jsonb refuses a
    lone surrogate, and the store says so plainly before writing."""
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    store.append("events", Event(kind="x", data={"score": float("nan")}))
    assert store.read("events")[0].data == {"score": None}
    with pytest.raises(StoreError, match="cannot store"):
        store.append("events", Event(kind="x", data={"quote": "a\ud800b"}))
    with pytest.raises(StoreError, match="cannot store"):
        store.write_note("p1", "a\ud800b")
    assert len(store.read("events")) == 1 and store.list_notes() == []


def test_a_failed_replacement_leaves_the_earlier_attachment_listed(
    db: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#482: the withdrawal and the new row are one transaction."""
    from django.db import DatabaseError

    from literate_server.store import models as m

    store = _store_type().create(tmp_path, "demo", name="Demo", review_type="scoping")
    store.add_attachment("notes.txt", b"raw", "the text")

    def broken(**kw: Any) -> None:
        raise DatabaseError("the connection was lost")

    with monkeypatch.context() as patch:
        patch.setattr(m.AttachmentRow.objects, "create", broken)
        with pytest.raises(DatabaseError):
            store.replace_attachment("notes.txt", b"new", "new text")
    assert store.list_attachments() == ["notes.txt"]
    assert store.read_attachment_text("notes.txt") == "the text"
    assert not m.AttachmentRow.objects.filter(withdrawn_as__isnull=False).exists()
    assert store.replace_attachment("notes.txt", b"new", "new text") == "001-notes.txt"


def test_an_attachment_with_a_nul_is_stored_without_it(db: None, tmp_path: Path) -> None:
    store = _store_type().create(tmp_path, "demo", "Demo", "scoping")
    add_attachment(store, "notes.txt", b"first", by="dana")
    add_attachment(store, "notes.txt", "Aim".encode("utf-16-le"), by="dana")  # NULs between
    assert store.read_attachment_text("notes.txt") == "Aim"
    assert store.list_attachments() == ["notes.txt"]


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


def test_the_library_is_read_in_one_query(db: None, tmp_path: Path) -> None:
    """#548: ``GET …/papers`` read the library one paper at a time, 2,000 queries for 2,000 papers."""
    from django.test.utils import CaptureQueriesContext

    store = _store_type().create(tmp_path, "big", "Big", "systematic")
    for i in range(30):
        store.write_paper(paper(f"p{i:02d}"))
    with CaptureQueriesContext(connection) as queries:
        papers = store.read_papers()
    assert [p.id for p in papers] == [f"p{i:02d}" for i in range(30)]
    assert len(queries) == 1
