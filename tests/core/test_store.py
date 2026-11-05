"""ProjectStore: layout, versioned documents, append-only logs, atomic writes (issue #3, H0-2)."""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from literate.core.models import (
    Answer,
    ChatMessage,
    CostRecord,
    Decision,
    Event,
    PageText,
    PaperRecord,
    ProjectMeta,
    SearchRun,
)
from literate.core.paths import InvalidNameError
from literate.core.store import (
    FILE_MODE,
    LOGS,
    SUBDIRS,
    CorruptProjectError,
    ProjectExistsError,
    ProjectNotFoundError,
    ProjectStore,
    RecordExistsError,
    StoreError,
    UnknownRecordError,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", "Demo review", "scoping")


def _paper(paper_id: str = "p1", **extra: object) -> PaperRecord:
    return PaperRecord(id=paper_id, title=f"Paper {paper_id}", **extra)  # type: ignore[arg-type]


def _decision(**extra: object) -> Decision:
    base: dict[str, object] = {
        "paper_id": "p1",
        "stage": "filter",
        "decision": "include",
        "criterion": "C1",
        "reason": "about LLM evaluation",
        "confidence": 0.8,
        "by": "agent",
    }
    return Decision.model_validate({**base, **extra})


# ---- lifecycle -----------------------------------------------------------------------------------


def test_create_and_open_roundtrip(tmp_path: Path) -> None:
    created = ProjectStore.create(tmp_path, "demo", "Demo review", "scoping")
    folder = tmp_path / "demo"
    assert created.path == folder
    for sub in SUBDIRS:
        assert (folder / sub).is_dir(), sub
    for log in LOGS:
        assert (folder / f"{log}.jsonl").is_file(), log
    raw = yaml.safe_load((folder / "project.yaml").read_text())
    assert raw["name"] == "Demo review"
    assert raw["review_type"] == "scoping"
    assert raw["settings_bundle"] == "scoping"
    assert raw["current_stage"] == "project"
    assert raw["stage_status"] == "not_started"
    assert raw["protocol_version"] == 0

    opened = ProjectStore.open(tmp_path, "demo")
    assert opened.meta == created.meta
    assert opened.slug == "demo"
    assert opened.meta.created.tzinfo is not None
    assert opened.meta.created <= datetime.now(UTC)
    assert ProjectStore.list_projects(tmp_path) == ["demo"]
    assert ProjectStore.list_projects(tmp_path / "missing") == []


def test_open_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(ProjectNotFoundError):
        ProjectStore.open(tmp_path, "nope")
    (tmp_path / "half").mkdir()  # a folder without project.yaml is not a project
    with pytest.raises(ProjectNotFoundError):
        ProjectStore.open(tmp_path, "half")


def test_create_existing_raises(tmp_path: Path) -> None:
    ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    with pytest.raises(ProjectExistsError):
        ProjectStore.create(tmp_path, "demo", "Demo again", "scoping")
    (tmp_path / "taken").mkdir()
    with pytest.raises(ProjectExistsError):
        ProjectStore.create(tmp_path, "taken", "Demo", "scoping")


def test_failed_create_leaves_no_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure part-way through create never leaves a half-made folder under the slug."""

    def boom(self: ProjectStore, meta: ProjectMeta) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ProjectStore, "_write_meta", boom)
    with pytest.raises(OSError, match="disk full"):
        ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []  # neither demo/ nor a .tmp- folder
    with pytest.raises(ProjectNotFoundError):
        ProjectStore.open(tmp_path, "demo")
    ProjectStore.create(tmp_path, "demo", "Demo", "scoping")  # the slug is not stuck
    assert ProjectStore.list_projects(tmp_path) == ["demo"]


def test_open_rejects_corrupt_or_mismatched_meta(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    meta_file = store.path / "project.yaml"
    meta_file.write_text("name: [unclosed\n")
    with pytest.raises(CorruptProjectError, match="not a valid project file"):
        ProjectStore.open(tmp_path, "demo")
    meta_file.write_text("name: Demo\n")  # parses, but misses required fields
    with pytest.raises(CorruptProjectError, match="not a valid project file"):
        ProjectStore.open(tmp_path, "demo")
    # a folder renamed by hand no longer matches the slug inside project.yaml
    (tmp_path / "demo").rename(tmp_path / "moved")
    ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    (tmp_path / "moved").rename(tmp_path / "other")
    (tmp_path / "other" / "project.yaml").write_text(
        (tmp_path / "demo" / "project.yaml").read_text()
    )
    with pytest.raises(CorruptProjectError, match="names slug 'demo'"):
        ProjectStore.open(tmp_path, "other")


def test_open_rejects_an_unknown_review_type(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    meta_file = store.path / "project.yaml"
    meta_file.write_text(
        meta_file.read_text().replace("review_type: scoping", "review_type: scopng")
    )
    with pytest.raises(CorruptProjectError, match="names review type 'scopng'; expected one of"):
        ProjectStore.open(tmp_path, "demo")


def test_list_projects_ignores_temp_and_invalid_folders(tmp_path: Path) -> None:
    ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    leftover = tmp_path / ".tmp-demo-deadbeef"
    leftover.mkdir()
    (leftover / "project.yaml").write_text("x: 1\n")
    (tmp_path / "Not-A-Slug").mkdir()
    (tmp_path / "Not-A-Slug" / "project.yaml").write_text("x: 1\n")
    assert ProjectStore.list_projects(tmp_path) == ["demo"]


@pytest.mark.parametrize("slug", ["../escape", "a/b", "Bad", "", "a b"])
def test_invalid_slug_creates_nothing(tmp_path: Path, slug: str) -> None:
    with pytest.raises(InvalidNameError):
        ProjectStore.create(tmp_path, slug, "Demo", "scoping")
    assert list(tmp_path.iterdir()) == []
    assert not (tmp_path.parent / "escape").exists()
    with pytest.raises(InvalidNameError):
        ProjectStore.open(tmp_path, slug)


# ---- project.yaml --------------------------------------------------------------------------------


def test_update_meta(store: ProjectStore) -> None:
    before = store.meta
    after = store.update_meta(current_stage="scoping", stage_status="drafting", protocol_version=1)
    assert after.current_stage == "scoping"
    assert after.stage_status == "drafting"
    assert after.protocol_version == 1
    assert after.created == before.created
    reopened = ProjectStore.open(store.path.parent, "demo")
    assert reopened.meta == after
    assert isinstance(reopened.meta, ProjectMeta)
    # the returned object is a copy: mutating it does not touch the store
    after.name = "changed"
    assert store.meta.name == "Demo review"
    assert not [p for p in store.path.iterdir() if p.name.startswith(".tmp-")]


def test_update_meta_rejects_unknown_field(store: ProjectStore) -> None:
    before = (store.path / "project.yaml").read_bytes()
    with pytest.raises(ValidationError):
        store.update_meta(colour="blue")
    with pytest.raises(ValidationError):
        store.update_meta(protocol_version=-1)
    with pytest.raises(ValueError, match="cannot change \\['slug'\\]"):
        store.update_meta(slug="other")
    with pytest.raises(ValueError, match="created"):
        store.update_meta(created=datetime.now(UTC))
    assert (store.path / "project.yaml").read_bytes() == before
    assert store.meta.current_stage == "project"


# ---- versioned documents -------------------------------------------------------------------------


def test_versioned_documents_increment_and_never_overwrite(store: ProjectStore) -> None:
    assert store.write_version("brief", "first") == 1
    assert store.write_version("brief", "second") == 2
    assert (store.path / "brief" / "brief.v001.md").read_text() == "first"
    assert (store.path / "brief" / "brief.v002.md").read_text() == "second"
    assert store.read_latest("brief") == (2, "second")
    assert store.read_version("brief", 1) == "first"
    assert store.list_versions("brief") == [1, 2]

    # a gap (e.g. a hand-copied v005) is respected: the next version is above the highest present
    (store.path / "brief" / "brief.v005.md").write_text("manual")
    assert store.write_version("brief", "sixth") == 6
    assert store.list_versions("brief") == [1, 2, 5, 6]
    assert (store.path / "brief" / "brief.v001.md").read_text() == "first"

    assert store.write_version("protocol", "questions: []\n") == 1
    assert (store.path / "protocol" / "questions.v001.yaml").is_file()
    assert store.write_version("report", "# Report") == 1
    assert (store.path / "reports" / "report.v001.md").is_file()
    assert store.list_versions("brief") == [1, 2, 5, 6]  # kinds do not interfere

    with pytest.raises(UnknownRecordError):
        store.read_version("brief", 3)
    with pytest.raises(ValueError, match="unknown document kind"):
        store.write_version("diary", "x")  # type: ignore[arg-type]


def test_version_files_are_created_exclusively(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if the version scan were wrong, an existing version file is never replaced."""
    store.write_version("brief", "first")
    monkeypatch.setattr(ProjectStore, "list_versions", lambda self, kind: [])
    with pytest.raises(StoreError, match="refusing to overwrite"):
        store.write_version("brief", "clobber")
    monkeypatch.undo()
    assert store.read_version("brief", 1) == "first"
    assert sorted(p.name for p in (store.path / "brief").iterdir()) == ["brief.v001.md"]


def test_version_create_falls_back_without_hard_links(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a file system without hard links the version is still created exclusively."""

    def no_links(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError(errno.ENOTSUP, "hard links not supported")

    monkeypatch.setattr(os, "link", no_links)
    assert store.write_version("brief", "first") == 1
    assert store.read_latest("brief") == (1, "first")
    monkeypatch.setattr(ProjectStore, "list_versions", lambda self, kind: [])
    with pytest.raises(StoreError, match="refusing to overwrite"):
        store.write_version("brief", "clobber")
    monkeypatch.undo()
    assert store.read_version("brief", 1) == "first"
    assert sorted(p.name for p in (store.path / "brief").iterdir()) == ["brief.v001.md"]


def test_a_failed_fallback_write_leaves_no_partial_version(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write_version("brief", "first")

    def no_links(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError(errno.ENOTSUP, "hard links not supported")

    real_fsync = os.fsync
    calls: list[int] = []

    def fsync_fails_in_fallback(fd: int) -> None:
        calls.append(fd)
        if len(calls) == 2:  # the temp file's fsync passes; the fallback's own fails
            raise OSError(errno.EIO, "disk error")
        real_fsync(fd)

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(os, "fsync", fsync_fails_in_fallback)
    with pytest.raises(OSError, match="disk error"):
        store.write_version("brief", "second")
    monkeypatch.undo()
    assert sorted(p.name for p in (store.path / "brief").iterdir()) == ["brief.v001.md"]
    assert store.list_versions("brief") == [1]


def test_both_write_paths_give_the_same_mode(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write_version("brief", "linked")

    def no_links(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError(errno.ENOTSUP, "hard links not supported")

    monkeypatch.setattr(os, "link", no_links)
    store.write_version("brief", "fallback")
    monkeypatch.undo()
    store.write_note("p1", "replaced in place")
    modes = {
        stat.S_IMODE(f.stat().st_mode)
        for f in [
            *(store.path / "brief").iterdir(),
            *(store.path / "notes").iterdir(),
            *(store.path / f"{log}.jsonl" for log in LOGS),
            store.path / "project.yaml",
        ]
    }
    assert modes == {FILE_MODE}


def test_text_reads_report_invalid_utf8(store: ProjectStore) -> None:
    store.write_version("brief", "first")
    store.write_note("p1", "note")
    (store.path / "brief" / "brief.v001.md").write_bytes(b"\xff\xfe")
    with pytest.raises(CorruptProjectError, match="brief version 1.*not valid UTF-8"):
        store.read_version("brief", 1)
    next(iter((store.path / "notes").iterdir())).write_bytes(b"\xff")
    with pytest.raises(CorruptProjectError, match="note for p1"):
        store.read_note("p1")
    store.write_report_artifact("prisma.md", b"\xff")
    with pytest.raises(CorruptProjectError, match="report artefact prisma.md"):
        store.read_report_artifact("prisma.md")


def test_list_versions_ignores_lookalike_files(store: ProjectStore) -> None:
    store.write_version("brief", "first")
    for name in ["brief.v009.md.bak", "brief.v010.md~", "old-brief.v011.md", "brief.v12.md"]:
        (store.path / "brief" / name).write_text("x")
    assert store.list_versions("brief") == [1]
    assert store.write_version("brief", "second") == 2


def test_read_latest_when_empty(store: ProjectStore) -> None:
    assert store.read_latest("brief") is None
    assert store.read_latest("protocol") is None
    assert store.list_versions("report") == []


# ---- logs ----------------------------------------------------------------------------------------


def test_logs_are_append_only(store: ProjectStore) -> None:
    d1 = _decision()
    d2 = _decision(paper_id="p2", decision="exclude", reason="not about LLMs")
    log_file = store.path / "decisions.jsonl"
    store.append("decisions", d1)
    first = log_file.read_bytes()
    store.append("decisions", d2)
    second = log_file.read_bytes()
    assert len(second) > len(first) and second.startswith(first)  # grows; prefix untouched
    assert store.read("decisions") == [d1, d2]

    lines = (store.path / "decisions.jsonl").read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["paper_id"] == "p1"
    assert json.loads(lines[1])["paper_id"] == "p2"

    # every log accepts its own model and reads it back in order
    answer = Answer(
        paper_id="p1", question_id="q1", answer="yes", quote="we find", page=3, by="agent"
    )
    chat = ChatMessage(role="user", text="search for more papers")
    event = Event(kind="stage.transition", stage="scoping", by="human", data={"to": "drafting"})
    cost = CostRecord(
        runtime="fake", model="fake-1", tokens_in=10, tokens_out=5, usd=0.0, prompt_hash="abc"
    )
    store.append("answers", answer)
    store.append("chat", chat)
    store.append("events", event)
    store.append("costs", cost)
    assert store.read("answers") == [answer]
    assert store.read("chat") == [chat]
    assert store.read("events") == [event]
    assert store.read("costs") == [cost]
    assert store.read("answers")[0].quote_check is None

    # no public method can truncate or rewrite a log
    log_methods = [n for n in dir(ProjectStore) if not n.startswith("_")]
    forbidden = re.compile(r"(clear|truncate|rewrite|delete|remove|reset|overwrite)")
    assert not [n for n in log_methods if forbidden.search(n)], log_methods
    with pytest.raises(ValueError, match="unknown log"):
        store.append("diary", d1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown log"):
        store.read("diary")  # type: ignore[call-overload]


def test_append_rejects_wrong_model(store: ProjectStore) -> None:
    with pytest.raises(TypeError, match="takes Decision"):
        store.append("decisions", ChatMessage(role="user", text="hi"))
    assert (store.path / "decisions.jsonl").read_text() == ""
    # a record mutated into an invalid state is refused at assignment time ...
    good = _decision()
    with pytest.raises(ValidationError):
        good.decision = "maybe"  # type: ignore[assignment]
    with pytest.raises(ValidationError):
        good.reason = ""
    assert good.decision == "include"
    # ... and one that bypassed validation (model_construct) is refused by append, so the log
    # never gets a line that would make it unreadable
    bad = Decision.model_construct(**{**good.model_dump(), "decision": "maybe", "quote": None})
    with pytest.raises(ValidationError):
        store.append("decisions", bad)
    bad_answer = Answer.model_construct(
        paper_id="p1", question_id="q1", answer="x", quote="", page=0, by="agent"
    )
    with pytest.raises(ValidationError):
        store.append("answers", bad_answer)
    assert (store.path / "decisions.jsonl").read_text() == ""
    assert (store.path / "answers.jsonl").read_text() == ""
    assert store.read("decisions") == []
    # the models themselves refuse incomplete records (SPEC §2 rules 2 and 3)
    with pytest.raises(ValidationError):
        Answer(paper_id="p1", question_id="q1", answer="yes", quote="", page=1, by="agent")
    with pytest.raises(ValidationError):
        Answer(paper_id="p1", question_id="q1", answer="yes", quote="q", page=0, by="agent")
    with pytest.raises(ValidationError):
        _decision(reason="")
    with pytest.raises(ValidationError):
        _decision(decision="maybe")
    with pytest.raises(ValidationError):
        _decision(extra_field=1)


def test_read_names_the_corrupt_line(store: ProjectStore) -> None:
    store.append("decisions", _decision())
    with open(store.path / "decisions.jsonl", "a") as handle:
        handle.write("{not json\n")
    with pytest.raises(CorruptProjectError, match="decisions.jsonl line 2"):
        store.read("decisions")
    (store.path / "decisions.jsonl").write_text('{"paper_id": "p1"}\n')
    with pytest.raises(CorruptProjectError, match="decisions.jsonl line 1"):
        store.read("decisions")


def test_missing_log_file_is_reported(store: ProjectStore) -> None:
    (store.path / "events.jsonl").unlink()
    with pytest.raises(CorruptProjectError, match="events.jsonl is missing"):
        store.read("events")
    with pytest.raises(CorruptProjectError, match="events.jsonl is missing"):
        store.append("events", Event(kind="x"))
    assert not (store.path / "events.jsonl").exists()  # append did not quietly recreate it


def test_logged_records_carry_a_protocol_version() -> None:
    """SPEC §2 rule 3: decisions, answers and LLM calls are logged against a protocol version."""
    assert _decision().protocol_version == 0
    assert _decision(protocol_version=3).protocol_version == 3
    answer = Answer(
        paper_id="p1", question_id="q1", answer="y", quote="q", page=1, by="a", protocol_version=2
    )
    assert answer.protocol_version == 2
    cost = CostRecord(runtime="fake", model="m", tokens_in=1, tokens_out=1, usd=0, prompt_hash="h")
    assert cost.protocol_version == 0
    assert SearchRun(run_id="r", database="d", query="q").protocol_version == 0
    with pytest.raises(ValidationError):
        _decision(protocol_version=-1)


def test_appended_records_survive_a_reopen(store: ProjectStore) -> None:
    store.append("decisions", _decision())
    reopened = ProjectStore.open(store.path.parent, "demo")
    assert len(reopened.read("decisions")) == 1
    reopened.append("decisions", _decision(paper_id="p2"))
    assert [d.paper_id for d in store.read("decisions")] == ["p1", "p2"]


# ---- atomic writes -------------------------------------------------------------------------------


def test_write_is_atomic_on_failure(store: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.write_paper(_paper("p1", year=2024))
    before = (store.path / "papers" / "p1.json").read_bytes()

    def boom(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        store.write_paper(_paper("p1", year=2025))
    with pytest.raises(OSError, match="disk full"):
        store.update_meta(current_stage="scoping")
    monkeypatch.undo()
    monkeypatch.setattr(os, "link", boom)  # version files are created with link, not replace
    with pytest.raises(OSError, match="disk full"):
        store.write_version("brief", "draft")
    monkeypatch.undo()

    assert (store.path / "papers" / "p1.json").read_bytes() == before
    assert store.read_paper("p1").year == 2024
    assert store.meta.current_stage == "project"
    assert ProjectStore.open(store.path.parent, "demo").meta.current_stage == "project"
    assert store.list_versions("brief") == []
    leftovers = [
        p for p in store.path.rglob("*") if p.name.startswith(".tmp-") or p.name.endswith("~")
    ]
    assert leftovers == []


def test_write_is_atomic_when_serialisation_fails(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure before the replace step (here: fsync) leaves no partial file behind."""
    store.write_note("p1", "original")

    def boom(fd: int) -> None:
        raise OSError("fsync failed")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError, match="fsync failed"):
        store.write_note("p1", "replacement")
    monkeypatch.undo()
    assert store.read_note("p1") == "original"
    assert sorted(p.name for p in (store.path / "notes").iterdir()) == ["p1.md"]


# ---- papers, text, searches, notes, files, artefacts ---------------------------------------------


def test_paper_and_text_roundtrip(store: ProjectStore) -> None:
    assert store.list_papers() == []
    assert not store.has_paper("p1")
    record = _paper("p1", authors=["A", "B"], year=2024, doi="10.1/x", found_via="search:r1")
    store.write_paper(record)
    assert store.has_paper("p1")
    assert store.read_paper("p1") == record
    assert store.list_papers() == ["p1"]
    assert json.loads((store.path / "papers" / "p1.json").read_text())["doi"] == "10.1/x"

    pages = [PageText(page=1, text="Abstract …"), PageText(page=2, text="Intro")]
    rel = store.write_pages("p1", pages)
    assert rel == "text/p1.pages.json"
    assert store.read_pages("p1") == pages
    store.write_paper(record.model_copy(update={"text_path": rel, "page_count": 2}))
    assert store.read_paper("p1").text_path == rel

    with pytest.raises(UnknownRecordError):
        store.read_paper("p9")
    with pytest.raises(UnknownRecordError):
        store.read_pages("p9")
    for bad in ["../p1", "p/1", "p.1", ""]:
        with pytest.raises(InvalidNameError):
            store.read_paper(bad)
        with pytest.raises(InvalidNameError):
            store.write_pages(bad, pages)
    with pytest.raises(InvalidNameError):
        store.write_paper(_paper("../escape"))
    with pytest.raises(ValidationError):
        PageText(page=0, text="")


def test_file_writes_revalidate_and_reads_report_corruption(store: ProjectStore) -> None:
    """model_copy(update=...) bypasses validation; the store re-checks values before writing."""
    record = _paper("p1", page_count=2)
    store.write_paper(record)
    with pytest.raises(ValidationError):
        store.write_paper(record.model_copy(update={"page_count": -1}))
    assert store.read_paper("p1").page_count == 2
    with pytest.raises(ValidationError):
        store.write_pages("p1", [PageText.model_construct(page=0, text="x")])
    with pytest.raises(UnknownRecordError):
        store.read_pages("p1")  # the rejected write left nothing behind
    run = SearchRun(run_id="r1", database="d", query="q")
    with pytest.raises(ValidationError):
        store.write_search_run(run.model_copy(update={"hits": -5}))
    assert store.list_search_runs() == []

    (store.path / "papers" / "p1.json").write_text("{not json")
    with pytest.raises(CorruptProjectError, match="not valid JSON"):
        store.read_paper("p1")
    (store.path / "papers" / "p1.json").write_text('{"id": "p1"}')
    with pytest.raises(CorruptProjectError, match="not a valid PaperRecord"):
        store.read_paper("p1")
    (store.path / "text" / "p1.pages.json").write_text('{"page": 1}')
    with pytest.raises(CorruptProjectError, match="not a list of pages"):
        store.read_pages("p1")
    (store.path / "text" / "p1.pages.json").write_text('[{"page": 0, "text": ""}]')
    with pytest.raises(CorruptProjectError, match="not a valid PageText"):
        store.read_pages("p1")
    (store.path / "searches" / "r1.json").write_text("[]")
    with pytest.raises(CorruptProjectError, match="not a valid SearchRun"):
        store.read_search_run("r1")


def test_search_run_roundtrip(store: ProjectStore) -> None:
    run = SearchRun(
        run_id="r1", database="arxiv", query="llm AND evaluation", hits=2, raw_ids=["a", "b"]
    )
    skipped = SearchRun(
        run_id="r2", database="ieee", query="llm", status="skipped", reason="IEEE_API_KEY not set"
    )
    store.write_search_run(run)
    store.write_search_run(skipped)
    assert store.read_search_run("r1") == run
    assert store.read_search_run("r2").reason == "IEEE_API_KEY not set"
    assert store.list_search_runs() == ["r1", "r2"]
    with pytest.raises(UnknownRecordError):
        store.read_search_run("r3")
    with pytest.raises(InvalidNameError):
        store.read_search_run("../r1")


def test_notes_roundtrip(store: ProjectStore) -> None:
    assert store.read_note("p1") is None
    store.write_note("p1", "Looks relevant.")
    assert store.read_note("p1") == "Looks relevant."
    store.write_note("p1", "Revised.")
    assert store.read_note("p1") == "Revised."
    assert (store.path / "notes" / "p1.md").is_file()
    with pytest.raises(InvalidNameError):
        store.write_note("../p1", "x")


def test_files_roundtrip(store: ProjectStore) -> None:
    assert store.list_files() == []
    path = store.add_file("paper one.pdf", b"%PDF-1.4 fake")
    assert path == store.path / "files" / "paper one.pdf"
    assert store.read_file("paper one.pdf") == b"%PDF-1.4 fake"
    assert store.file_path("paper one.pdf") == path
    assert store.list_files() == ["paper one.pdf"]
    with pytest.raises(UnknownRecordError):
        store.read_file("missing.pdf")
    for bad in ["../x.pdf", ".env", "a/b.pdf", "a..b"]:
        with pytest.raises(InvalidNameError):
            store.add_file(bad, b"x")
    (store.path / "files" / ".tmp-abc123~").write_bytes(b"crash leftover")
    assert store.list_files() == ["paper one.pdf"]
    store.add_file("Müller 2023.pdf", b"x")
    assert store.list_files() == ["Müller 2023.pdf", "paper one.pdf"]


def test_report_artifacts(store: ProjectStore) -> None:
    with pytest.raises(UnknownRecordError):
        store.read_report_artifact("prisma.json")
    store.write_report_artifact("prisma.json", '{"identified": 9}')
    store.write_report_artifact("references.bib", "@article{x}")
    store.write_report_artifact("papers.csv", b"id,title\n")
    assert store.read_report_artifact("prisma.json") == '{"identified": 9}'
    assert store.read_report_artifact("papers.csv") == "id,title\n"
    store.write_report_artifact("prisma.json", '{"identified": 10}')  # regenerated: replaced
    assert store.read_report_artifact("prisma.json") == '{"identified": 10}'
    with pytest.raises(ValueError, match="unknown report artefact"):
        store.write_report_artifact("../../evil.txt", "x")
    with pytest.raises(ValueError, match="unknown report artefact"):
        store.write_report_artifact("report.v001.md", "x")  # the report text is versioned instead


# ---- design rules --------------------------------------------------------------------------------

WRITE_PATTERNS = re.compile(
    r"""open\([^)]*["'](?:[wax]|r\+)|"""  # open()/Path.open() in a writing mode
    r"""\.(?:write_text|write_bytes|mkdir|touch|unlink|rmdir|rename|symlink_to|hardlink_to)\(|"""
    r"""\.replace\((?![^)]*["'])|"""  # Path.replace(other); str.replace("a", "b") has literals
    r"""os\.(?:open|mkdir|makedirs|rename|replace|remove|unlink|rmdir|link|symlink|truncate|"""
    r"""ftruncate|write)\(|"""
    r"""shutil\.(?:copy\w*|move|rmtree)\(|"""
    r"""tempfile\.(?:NamedTemporaryFile|TemporaryFile|mkstemp|mkdtemp|TemporaryDirectory)\("""
)
VENDOR_SDKS = re.compile(r"^\s*(import|from)\s+(openai|anthropic|claude_agent_sdk|codex)\b", re.M)
# Modules allowed to write files. Extend only with a reason: writes to a project folder belong in
# store.py (SPEC §3.1); writes elsewhere (eval results, exports to a user path) need an entry.
ALLOWED_WRITERS = {
    "literate/core/store.py",
    "literate/evaluation.py",
    "literate/runtime/codex_adapter.py",
    "literate/runtime/mcp_server.py",
}
"""The store owns project folders; the eval writes its result under ``eval/results/``, the MCP
server the submitted output to the file its parent process names, and the codex adapter the output
schema to a temporary directory outside the project."""


@pytest.mark.parametrize(
    "snippet",
    [
        'open(p, "w")',
        "open(p, 'a', encoding='utf-8')",
        'open(p, mode="x")',
        'open(p, "r+")',
        "path.write_text(s)",
        "path.write_bytes(b)",
        "path.mkdir(parents=True)",
        "path.touch()",
        "path.unlink()",
        "path.rename(other)",
        "path.replace(other)",
        'path.open("w")',
        "os.open(p, os.O_WRONLY)",
        "os.mkdir(p)",
        "os.makedirs(p)",
        "os.rename(a, b)",
        "os.replace(a, b)",
        "os.remove(p)",
        "os.unlink(p)",
        "os.link(a, b)",
        "shutil.copy(a, b)",
        "shutil.copyfile(a, b)",
        "shutil.move(a, b)",
        "shutil.rmtree(p)",
        "tempfile.NamedTemporaryFile(dir=d)",
        "tempfile.mkstemp()",
        "tempfile.mkdtemp()",
    ],
)
def test_write_tripwire_catches_known_patterns(snippet: str) -> None:
    assert WRITE_PATTERNS.search(snippet), snippet


@pytest.mark.parametrize(
    "snippet",
    ['open(p, encoding="utf-8")', 'open(p, "r")', "path.read_text()", "os.path.exists(p)"],
)
def test_write_tripwire_ignores_reads(snippet: str) -> None:
    assert not WRITE_PATTERNS.search(snippet), snippet


def test_only_store_writes_files() -> None:
    src = ROOT / "src"
    offenders = []
    for file in src.rglob("*.py"):
        rel = str(file.relative_to(src))
        text = file.read_text()
        if rel not in ALLOWED_WRITERS and WRITE_PATTERNS.search(text):
            offenders.append(rel)
        assert not VENDOR_SDKS.search(text) or rel.startswith("literate/runtime/"), rel
    assert offenders == [], f"file writes outside ProjectStore: {offenders}"


def test_create_validates_review_type(tmp_path: Path) -> None:
    from literate.core.review_types import UnknownBundleError

    with pytest.raises(UnknownBundleError, match="unknown review type"):
        ProjectStore.create(tmp_path, "demo", "Demo", "umbrella")
    with pytest.raises(UnknownBundleError, match="unknown settings bundle"):
        ProjectStore.create(tmp_path, "demo", "Demo", "scoping", settings_bundle="fast")
    assert not (tmp_path / "demo").exists()  # nothing was created
    assert not any(tmp_path.iterdir())
    store = ProjectStore.create(tmp_path, "demo", "Demo", "rapid", settings_bundle="systematic")
    assert store.meta.review_type == "rapid" and store.meta.settings_bundle == "systematic"


def test_settings_bundle_of_project(tmp_path: Path) -> None:
    from literate.core.review_types import BUNDLES, UnknownBundleError

    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    assert store.settings is BUNDLES["scoping"]
    assert ProjectStore.open(tmp_path, "demo").settings.reporting_checklist == "PRISMA-ScR"
    # a folder naming a bundle this build does not have still opens; reading the bundle fails
    store.update_meta(settings_bundle="fast")
    reopened = ProjectStore.open(tmp_path, "demo")
    assert reopened.meta.settings_bundle == "fast"
    with pytest.raises(UnknownBundleError):
        _ = reopened.settings


def test_create_search_run_never_replaces(store: ProjectStore) -> None:
    run = SearchRun(run_id="pilot-1", database="arxiv", query="x", kind="pilot")
    store.create_search_run(run)
    with pytest.raises(RecordExistsError, match="pilot-1"):
        store.create_search_run(run.model_copy(update={"query": "other"}))
    assert store.read_search_run("pilot-1").query == "x"


def test_add_file_refuses_a_name_that_differs_only_in_case(store: ProjectStore) -> None:
    store.add_file("Paper.pdf", b"first")
    with pytest.raises(RecordExistsError, match="files/Paper.pdf differs from 'paper.PDF'"):
        store.add_file("paper.PDF", b"second")
    assert store.list_files() == ["Paper.pdf"] and store.read_file("Paper.pdf") == b"first"
    store.add_file("Paper.pdf", b"replaced")  # the exact name still replaces
    assert store.read_file("Paper.pdf") == b"replaced"


def test_add_file_replaces_the_exact_name_beside_a_case_variant(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a case-sensitive file system both may exist; each still replaces itself."""
    store.add_file("a.pdf", b"one")
    real = ProjectStore.list_files
    monkeypatch.setattr(ProjectStore, "list_files", lambda self: sorted([*real(self), "A.pdf"]))
    store.add_file("a.pdf", b"two")
    assert store.read_file("a.pdf") == b"two"
