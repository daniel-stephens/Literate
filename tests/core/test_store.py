"""ProjectStore: layout, versioned documents, append-only logs, atomic writes (issue #3, H0-2)."""

from __future__ import annotations

import json
import os
import re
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
    LOGS,
    SUBDIRS,
    ProjectExistsError,
    ProjectNotFoundError,
    ProjectStore,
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


def test_read_latest_when_empty(store: ProjectStore) -> None:
    assert store.read_latest("brief") is None
    assert store.read_latest("protocol") is None
    assert store.list_versions("report") == []


# ---- logs ----------------------------------------------------------------------------------------


def test_logs_are_append_only(store: ProjectStore) -> None:
    d1 = _decision()
    d2 = _decision(paper_id="p2", decision="exclude", reason="not about LLMs")
    store.append("decisions", d1)
    store.append("decisions", d2)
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
    assert store.list_files() == ["paper one.pdf"]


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
    r"""open\([^)]*["'][wax]|\.write_text\(|\.write_bytes\(|os\.replace\(|os\.rename\(|"""
    r"""shutil\.(copy|move)|NamedTemporaryFile|\.mkdir\(|\.touch\(|\.unlink\(|os\.remove\("""
)
VENDOR_SDKS = re.compile(r"^\s*(import|from)\s+(openai|anthropic|claude_agent_sdk|codex)\b", re.M)
# Modules allowed to write files. Extend only with a reason: writes to a project folder belong in
# store.py (SPEC §3.1); writes elsewhere (eval results, exports to a user path) need an entry.
ALLOWED_WRITERS = {"literate/core/store.py"}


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
