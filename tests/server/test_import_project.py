"""``importproject`` (#980): a review kept in a folder, copied into the Postgres store, reads the
same through the API's readers, keeps its times and actors, and is all or nothing."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, get_args

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import override_settings

from literate.api.projects import status_view
from literate.core.flowcounts import review_flow
from literate.core.prisma import prisma_flow
from literate.core.store import LOGS, REPORT_ARTIFACTS, DocumentKind, ProjectStore
from literate.core.store_api import Store
from tests.fixtures.searched_project import load_searched
from tests.stages import test_appraisal

pytestmark = pytest.mark.postgres


def _postgres(root: Path, slug: str) -> Store:
    from literate_server.store.postgres import PostgresStore  # needs Django set up

    return PostgresStore.open(root, slug)


def _import(folder: Path, files: Path, *args: str) -> str:
    out = io.StringIO()
    with override_settings(LITERATE_FILES_DIR=str(files)):
        call_command("importproject", str(folder), *args, stdout=out)
    return out.getvalue()


def _reads(store: Store) -> dict[str, Any]:
    """What the API shows of a project, minus where it is kept."""
    status = status_view(store)
    status.pop("location", None)
    return {
        "status": status,
        "papers": [p.model_dump() for p in store.read_papers()],
        "logs": {log: [r.model_dump() for r in store.read(log)] for log in LOGS},  # type: ignore[call-overload]
        "flow": review_flow(store).model_dump(),
        "prisma": prisma_flow(store).model_dump(),
        "pages": {p: [x.model_dump() for x in store.read_pages(p)] for p in _with_text(store)},
        "files": {name: store.read_file(name) for name in store.list_files()},
        "attachments": {
            name: (store.read_attachment_text(name), dict(store.layout_files(["attachments"])))
            for name in store.list_attachments()
        },
        "reports": {
            name: store.read_report_artifact_bytes(name)
            for name in sorted(REPORT_ARTIFACTS)
            if store.report_artifact_info(name) is not None
        },
        "config": store.read_config_text(),
    }


def _with_text(store: Store) -> list[str]:
    found = []
    for paper in store.list_papers():
        try:
            store.read_pages(paper)
        except Exception:  # no page text for this paper
            continue
        found.append(paper)
    return found


def _versions(store: Store) -> dict[tuple[str, int], tuple[str, Any]]:
    found = {}
    for kind in get_args(DocumentKind):
        for number in store.list_versions(kind):
            info = store.version_info(kind, number)
            found[(kind, number)] = (store.read_version(kind, number), info and info.modified)
    return found


@pytest.mark.parametrize("which", ["searched", "appraisal"])
def test_an_imported_project_reads_the_same(db: None, tmp_path: Path, which: str) -> None:
    if which == "searched":
        load_searched(tmp_path / "folders")
        folder = tmp_path / "folders" / "demo"
    else:
        flow = test_appraisal.at_appraisal(tmp_path / "folders")
        flow.store.add_file("a.pdf", b"%PDF-1.4 the report of paper a")
        # review of #982, R1-4: one of each record the fixtures lack
        flow.store.add_attachment("guide.txt", b"screen for agents only", "screen for agents only")
        flow.store.write_report_artifact("prisma.md", "# PRISMA\n4 records")
        flow.store.write_config_text("runtime: fake\n")
        folder = tmp_path / "folders" / flow.store.slug
    source = ProjectStore.open(folder.parent, folder.name)
    files = tmp_path / "files"
    said = _import(folder, files)
    target = _postgres(files, source.slug)
    assert _reads(target) == _reads(source)
    assert _versions(target) == _versions(source)  # numbers, texts and times
    assert target.meta == source.meta  # the stage, its approvals and the creation time
    assert target.read_config_text() == source.read_config_text()
    assert f"Imported {source.slug} at {source.meta.current_stage}" in said
    if which == "appraisal":  # the comparison above held these, not empty lists
        assert _reads(target)["attachments"] and _reads(target)["reports"]
        assert target.read_config_text() == "runtime: fake\n"


def test_log_records_keep_their_times_and_actors(db: None, tmp_path: Path) -> None:
    load_searched(tmp_path / "folders")
    source = ProjectStore.open(tmp_path / "folders", "demo")
    _import(tmp_path / "folders" / "demo", tmp_path / "files")
    target = _postgres(tmp_path / "files", "demo")
    events = target.read("events")
    assert [(e.time, e.by, e.kind) for e in events] == [
        (e.time, e.by, e.kind) for e in source.read("events")
    ]
    assert {e.by for e in events} >= {"rosa", "dana"}


def test_an_existing_slug_is_refused_unless_another_is_given(db: None, tmp_path: Path) -> None:
    load_searched(tmp_path / "folders")
    folder = tmp_path / "folders" / "demo"
    _import(folder, tmp_path / "files")
    with pytest.raises(CommandError, match="already exists"):
        _import(folder, tmp_path / "files")
    said = _import(folder, tmp_path / "files", "--slug", "demo-copy")
    assert "samples are drawn by slug" in said  # a new slug draws them again
    assert _postgres(tmp_path / "files", "demo-copy").meta.slug == "demo-copy"


def test_the_owner_is_set_and_the_import_recorded(db: None, tmp_path: Path) -> None:
    from literate_server.activity.models import Activity
    from literate_server.members import role_of

    ada = get_user_model().objects.create_user("ada", password="a long test password")
    load_searched(tmp_path / "folders")
    said = _import(tmp_path / "folders" / "demo", tmp_path / "files", "--owner", "ada")
    assert role_of(ada, "demo") == "owner"
    assert "ada is its owner" in said
    row = Activity.objects.get(kind="importproject")
    assert (row.username, row.project) == ("ada", "demo")


def test_an_unknown_owner_is_refused_before_anything_is_written(db: None, tmp_path: Path) -> None:
    from literate_server.store.models import Project

    load_searched(tmp_path / "folders")
    with pytest.raises(CommandError, match="no user named 'nobody'"):
        _import(tmp_path / "folders" / "demo", tmp_path / "files", "--owner", "nobody")
    assert not Project.objects.filter(slug="demo").exists()


def test_a_failure_part_way_keeps_nothing(
    db: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate_server.store.models import Project
    from literate_server.store.postgres import PostgresStore

    flow = test_appraisal.at_appraisal(tmp_path / "folders")
    flow.store.add_file("a.pdf", b"%PDF-1.4 a")
    flow.store.add_file("b.pdf", b"%PDF-1.4 b")
    files = tmp_path / "files"
    earlier = files / "sys" / "left-from-before.txt"  # bytes already on the volume stay
    earlier.parent.mkdir(parents=True)
    earlier.write_text("kept")
    real = PostgresStore.add_file
    calls: list[str] = []

    def add_file(self: PostgresStore, name: str, data: bytes) -> Any:
        calls.append(name)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        return real(self, name, data)

    monkeypatch.setattr(PostgresStore, "add_file", add_file)
    with pytest.raises(CommandError, match="nothing imported: .*No space left on device"):
        _import(tmp_path / "folders" / "sys", files)
    assert not Project.objects.filter(slug="sys").exists()
    assert [p for p in files.rglob("*") if p.is_file()] == [earlier]


def test_withdrawn_attachments_are_refused(db: None, tmp_path: Path) -> None:
    from literate_server.store.models import Project

    flow = test_appraisal.at_appraisal(tmp_path / "folders")
    flow.store.add_attachment("notes.txt", b"old notes", "old notes")
    flow.store.withdraw_attachment("notes.txt")
    with pytest.raises(CommandError, match="withdrawn attachments"):
        _import(tmp_path / "folders" / "sys", tmp_path / "files")
    assert not Project.objects.filter(slug="sys").exists()


def test_a_folder_that_is_not_a_project_is_refused(db: None, tmp_path: Path) -> None:
    (tmp_path / "folders" / "empty").mkdir(parents=True)
    with pytest.raises(CommandError, match="is not a project folder"):
        _import(tmp_path / "folders" / "empty", tmp_path / "files")


def test_a_refused_import_leaves_another_imports_files_alone(
    db: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #982, R1-2: an import refused for its slug takes nothing away under that slug's
    folder, even bytes the project's own writer adds while it runs."""
    from literate_server.store.postgres import PostgresStore

    load_searched(tmp_path / "folders")
    folder, files = tmp_path / "folders" / "demo", tmp_path / "files"
    _import(folder, files)
    real = PostgresStore.create.__func__  # type: ignore[attr-defined]
    meanwhile = files / "demo" / "blobs" / "written-meanwhile"

    def create(cls: type[PostgresStore], root: Path, slug: str, *args: Any) -> Any:
        meanwhile.parent.mkdir(parents=True, exist_ok=True)
        meanwhile.write_bytes(b"the live project's upload")  # while the second import runs
        return real(cls, root, slug, *args)

    monkeypatch.setattr(PostgresStore, "create", classmethod(create))
    with pytest.raises(CommandError, match="already exists"):
        _import(folder, files)
    assert meanwhile.read_bytes() == b"the live project's upload"
