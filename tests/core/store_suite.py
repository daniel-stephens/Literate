"""The store suite (H10-2, #475): the behaviour every :class:`~literate.core.store_api.Store` must
show, written against the interface alone, so the folder store and the Postgres store (H10-3) pass
the same tests.

To run it against a store, subclass :class:`StoreSuite` in a ``test_*.py`` module and give it a
``store_type`` fixture that returns the store class (``tests/core/test_store_suite.py`` does this
for the folder store). A test there fails when a ``Store`` member is used by no test here.

Tests here touch nothing but ``Store`` members: no paths, no files, no SQL. Behaviour that depends
on how a store keeps its records (file names, atomic renames, a hand-edited folder) is tested
beside that store (``tests/core/test_store.py`` for the folder store).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from literate.core.models import (
    Answer,
    Appraisal,
    ChatMessage,
    CostRecord,
    Decision,
    Event,
    PageText,
    PaperRecord,
    ProjectMeta,
    Retrieval,
    SearchRun,
    Study,
)
from literate.core.paths import InvalidNameError
from literate.core.review_types import BUNDLES, UnknownBundleError
from literate.core.store import (
    ATTEMPT_STARTED,
    AttemptsNotSupportedError,
    ProjectExistsError,
    ProjectNotFoundError,
    RecordExistsError,
    StoreError,
    UnknownRecordError,
)
from literate.core.store_api import Store, StoredFile


def paper(paper_id: str = "p1", **extra: object) -> PaperRecord:
    """A minimal valid paper."""
    return PaperRecord(id=paper_id, title=f"Paper {paper_id}", **extra)  # type: ignore[arg-type]


def decision(**extra: object) -> Decision:
    """A valid screening decision, with ``extra`` fields changed."""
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


def _one_of_each_log() -> dict[str, Any]:
    """A valid record for every log; building them checks the model names the suite expects."""
    return {
        "decisions": decision(),
        "answers": Answer(
            paper_id="p1", question_id="q1", answer="yes", quote="we find", page=3, by="agent"
        ),
        "chat": ChatMessage(role="user", text="search for more papers"),
        "events": Event(kind="stage.transition", stage="scoping", by="human", data={"to": "x"}),
        "costs": CostRecord(
            runtime="fake", model="fake-1", tokens_in=10, tokens_out=5, usd=0.0, prompt_hash="abc"
        ),
        "retrievals": Retrieval(
            paper_id="p1", status="not_retrieved", reason="paywalled", by="human"
        ),
        "studies": Study(study_id="s1", report_ids=["p1", "p2"], primary_report="p2", by="human"),
        "appraisals": Appraisal(
            id="ap1",
            study_id="s1",
            paper_id="p2",
            tool="se-quality-2008",
            tool_version="1",
            item_id="Q1",
            judgement="yes",
            reason="The aims are stated.",
            by="human",
        ),
    }


class StoreSuite:
    """Behaviour tests any store must pass. Subclasses provide ``store_type``."""

    @pytest.fixture
    def store_type(self) -> type[Store]:
        raise NotImplementedError("a subclass gives the store class under test")

    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        return tmp_path

    @pytest.fixture
    def store(self, store_type: type[Store], root: Path) -> Store:
        return store_type.create(root, "demo", "Demo review", "scoping")

    # ---- projects --------------------------------------------------------------------------------

    def test_create_open_and_list(self, store_type: type[Store], root: Path) -> None:
        assert store_type.list_projects(root) == []
        created = store_type.create(root, "demo", "Demo review", "scoping")
        store_type.create(root, "b-demo", "Another", "rapid", settings_bundle="systematic")
        opened = store_type.open(root, "demo")
        assert opened.slug == created.slug == "demo"
        assert opened.meta == created.meta
        meta = opened.meta
        assert (meta.name, meta.review_type, meta.settings_bundle) == (
            "Demo review",
            "scoping",
            "scoping",
        )
        assert (meta.current_stage, meta.stage_status, meta.protocol_version) == (
            "project",
            "not_started",
            0,
        )
        assert meta.created.tzinfo is not None and meta.created <= datetime.now(UTC)
        assert store_type.list_projects(root) == ["b-demo", "demo"]
        assert store_type.list_projects(root / "missing") == []

    def test_project_errors(self, store_type: type[Store], root: Path) -> None:
        with pytest.raises(ProjectNotFoundError):
            store_type.open(root, "nope")
        store_type.create(root, "demo", "Demo", "scoping")
        with pytest.raises(ProjectExistsError):
            store_type.create(root, "demo", "Demo again", "scoping")
        for slug in ["../escape", "a/b", "Bad", "", "a b"]:
            with pytest.raises(InvalidNameError):
                store_type.create(root, slug, "Demo", "scoping")
            with pytest.raises(InvalidNameError):
                store_type.open(root, slug)
        with pytest.raises(UnknownBundleError, match="unknown review type"):
            store_type.create(root, "other", "Demo", "umbrella")
        with pytest.raises(UnknownBundleError, match="unknown settings bundle"):
            store_type.create(root, "other", "Demo", "scoping", settings_bundle="fast")
        assert store_type.list_projects(root) == ["demo"]  # nothing half-made is listed
        assert issubclass(ProjectNotFoundError, StoreError)

    def test_location_names_one_project(
        self, store: Store, store_type: type[Store], root: Path
    ) -> None:
        other = store_type.create(root, "other", "Other", "scoping")
        assert isinstance(store.location, str) and store.location
        assert store_type.open(root, "demo").location == store.location
        assert other.location != store.location

    # ---- meta and config -------------------------------------------------------------------------

    def test_update_meta_merges_re_reads_and_copies(
        self, store: Store, store_type: type[Store], root: Path
    ) -> None:
        stale = store_type.open(root, "demo")
        after = store.update_meta(current_stage="scoping", stage_status="drafting")
        assert (after.current_stage, after.stage_status) == ("scoping", "drafting")
        assert stale.update_meta(protocol_version=1).current_stage == "scoping"  # not written back
        reopened = store_type.open(root, "demo")
        assert reopened.meta == ProjectMeta.model_validate(
            {**after.model_dump(), "protocol_version": 1}
        )
        after.name = "changed"  # the result is a copy
        assert store.meta.name == "Demo review"

    def test_update_meta_refuses_without_writing(
        self, store: Store, store_type: type[Store], root: Path
    ) -> None:
        before = store.meta
        with pytest.raises(ValidationError):
            store.update_meta(colour="blue")
        with pytest.raises(ValidationError):
            store.update_meta(protocol_version=-1)
        with pytest.raises(ValueError, match="slug"):
            store.update_meta(slug="other")
        with pytest.raises(ValueError, match="created"):
            store.update_meta(created=datetime.now(UTC))
        assert store_type.open(root, "demo").meta == before

    def test_settings(self, store: Store, store_type: type[Store], root: Path) -> None:
        assert store.settings is BUNDLES["scoping"]
        store.update_meta(settings_bundle="fast")  # a bundle this build does not have
        reopened = store_type.open(root, "demo")
        assert reopened.meta.settings_bundle == "fast"
        with pytest.raises(UnknownBundleError):
            _ = reopened.settings

    def test_config_text(self, store: Store) -> None:
        assert store.read_config_text() is None
        store.write_config_text("runtime: fake\n")
        store.write_config_text("runtime: openai # é\n")
        assert store.read_config_text() == "runtime: openai # é\n"

    # ---- versioned documents ---------------------------------------------------------------------

    def test_versions_count_from_one_per_kind(self, store: Store) -> None:
        assert store.list_versions("brief") == [] and store.read_latest("brief") is None
        assert store.write_version("brief", "first") == 1
        assert store.write_version("brief", "second é") == 2
        assert store.write_version("protocol", "questions: []\n") == 1
        assert store.list_versions("brief") == [1, 2] and store.list_versions("protocol") == [1]
        assert store.read_version("brief", 1) == "first"
        assert store.read_latest("brief") == (2, "second é")
        assert store.list_versions("report") == []
        with pytest.raises(UnknownRecordError):
            store.read_version("brief", 3)
        with pytest.raises(ValueError, match="unknown document kind"):
            store.write_version("diary", "x")  # type: ignore[arg-type]

    def test_version_info(self, store: Store) -> None:
        assert store.version_info("report", 1) is None
        store.write_version("report", "# Report é\n")
        info = store.version_info("report", 1)
        assert isinstance(info, StoredFile)
        assert info.size == len("# Report é\n".encode()) and info.modified.tzinfo is not None
        assert info.name  # the contract does not fix the name, only that there is one

    # ---- logs ------------------------------------------------------------------------------------

    def test_every_log_reads_back_in_append_order(
        self, store: Store, store_type: type[Store], root: Path
    ) -> None:
        records = _one_of_each_log()
        for log, record in records.items():
            assert store.read(log) == []  # type: ignore[call-overload]
            store.append(log, record)  # type: ignore[arg-type]
        later = decision(paper_id="p2", decision="exclude", reason="not about LLMs")
        store_type.open(root, "demo").append("decisions", later)  # another store object
        for log, record in records.items():
            expected = [record, later] if log == "decisions" else [record]
            assert store.read(log) == expected, log  # type: ignore[call-overload]
        with pytest.raises(ValueError, match="unknown log"):
            store.append("diary", later)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="unknown log"):
            store.read("diary")  # type: ignore[call-overload]

    def test_append_refuses_a_wrong_or_invalid_record(self, store: Store) -> None:
        with pytest.raises(TypeError, match="takes Decision"):
            store.append("decisions", ChatMessage(role="user", text="hi"))
        bad = Decision.model_construct(**{**decision().model_dump(), "decision": "maybe"})
        with pytest.raises(ValidationError):
            store.append("decisions", bad)
        assert store.read("decisions") == []

    def test_no_member_rewrites_a_log(self, store_type: type[Store]) -> None:
        forbidden = re.compile(r"(clear|truncate|rewrite|delete|remove|reset|overwrite)")
        assert not [n for n in dir(store_type) if not n.startswith("_") and forbidden.search(n)]

    def test_event_numbers_are_a_resumable_cursor(self, store: Store) -> None:
        assert store.read_events_since(0) == [] and store.last_event_number() == 0
        for kind in ("a", "b", "c"):
            store.append("events", Event(kind=kind))
        events = store.read_events_since(0)
        assert [e.kind for _, e in events] == ["a", "b", "c"]
        numbers = [n for n, _ in events]
        assert numbers[0] >= 1 and numbers == sorted(set(numbers))
        assert store.last_event_number() == numbers[-1]
        assert [e.kind for _, e in store.read_events_since(numbers[0])] == ["b", "c"]
        assert store.read_events_since(numbers[-1]) == []
        store.append("events", Event(kind="d"))
        [(number, event)] = store.read_events_since(numbers[-1])
        assert number > numbers[-1] and event == store.read("events")[-1]

    def test_decisions_since_a_cursor(self, store: Store) -> None:
        """#847: the decisions appended after a cursor, and the cursor to pass next."""
        start, none = store.read_decisions_since(0)
        assert none == []
        for p in ("p1", "p2"):
            store.append("decisions", decision(paper_id=p))
        cursor, first = store.read_decisions_since(start)
        assert [d.paper_id for d in first] == ["p1", "p2"] and cursor > start
        assert store.read_decisions_since(cursor) == (cursor, [])  # nothing new: same cursor
        store.append("decisions", decision(paper_id="p3"))
        later, new = store.read_decisions_since(cursor)
        assert [d.paper_id for d in new] == ["p3"] and later > cursor
        assert new[0] == store.read("decisions")[-1]
        assert [d.paper_id for d in store.read_decisions_since(0)[1]] == ["p1", "p2", "p3"]

    # ---- papers, page text, search runs, notes ---------------------------------------------------

    def test_read_papers_is_every_paper_in_list_order(self, store: Store) -> None:
        """#548: one read of the library gives what reading each listed paper gives."""
        assert store.read_papers() == []
        for paper_id in ("p3", "p1", "p2"):
            store.write_paper(paper(paper_id, year=2020))
        assert store.read_papers() == [store.read_paper(i) for i in store.list_papers()]
        assert [p.id for p in store.read_papers()] == ["p1", "p2", "p3"]

    def test_papers_and_pages(self, store: Store) -> None:
        assert store.list_papers() == [] and not store.has_paper("p1")
        record = paper("p1", authors=["A", "B"], year=2024, doi="10.1/x")
        store.write_paper(paper("p2"))
        store.write_paper(record)
        assert store.has_paper("p1") and store.read_paper("p1") == record
        assert store.list_papers() == ["p1", "p2"]
        store.write_paper(record.model_copy(update={"year": 2025}))  # replaced
        assert store.read_paper("p1").year == 2025
        with pytest.raises(ValidationError):
            store.write_paper(record.model_copy(update={"page_count": -1}))
        assert store.read_paper("p1").page_count is None
        pages = [PageText(page=1, text="Abstract …"), PageText(page=2, text="Intro")]
        assert store.write_pages("p1", pages) == "text/p1.pages.json"
        assert store.read_pages("p1") == pages
        with pytest.raises(UnknownRecordError):
            store.read_paper("p9")
        with pytest.raises(UnknownRecordError):
            store.read_pages("p2")
        for bad in ["../p1", "p/1", "p.1", ""]:
            with pytest.raises(InvalidNameError):
                store.read_paper(bad)
            with pytest.raises(InvalidNameError):
                store.write_pages(bad, pages)
        with pytest.raises(InvalidNameError):
            store.write_paper(paper("../escape"))
        assert store.list_papers() == ["p1", "p2"]

    def test_search_runs(self, store: Store) -> None:
        run = SearchRun(run_id="r1", database="arxiv", query="llm", hits=2, raw_ids=["a", "b"])
        assert store.list_search_runs() == []
        skipped = SearchRun(
            run_id="r2",
            database="ieee",
            query="llm",
            status="skipped",
            reason="IEEE_API_KEY not set",
        )
        store.write_search_run(skipped)
        store.write_search_run(run)
        replaced = run.model_copy(update={"hits": 3})
        store.write_search_run(replaced)
        assert store.read_search_run("r1") == replaced
        assert store.read_search_run("r2") == skipped
        assert store.list_search_runs() == ["r1", "r2"]
        store.create_search_run(SearchRun(run_id="pilot-1", database="arxiv", query="x"))
        with pytest.raises(RecordExistsError, match="pilot-1"):
            store.create_search_run(SearchRun(run_id="pilot-1", database="arxiv", query="y"))
        assert store.read_search_run("pilot-1").query == "x"
        with pytest.raises(UnknownRecordError):
            store.read_search_run("r3")
        for bad in ["../r1", "r/1", ""]:
            with pytest.raises(InvalidNameError):
                store.read_search_run(bad)
            with pytest.raises(InvalidNameError):
                store.write_search_run(run.model_copy(update={"run_id": bad}))
            with pytest.raises(InvalidNameError):
                store.create_search_run(run.model_copy(update={"run_id": bad}))
        assert store.list_search_runs() == ["pilot-1", "r1", "r2"]

    def test_notes(self, store: Store) -> None:
        assert store.read_note("p1") is None and store.list_notes() == []
        store.write_note("p2", "Later.")
        store.write_note("p1", "Looks relevant.")
        store.write_note("p1", "Revised.")
        assert store.read_note("p1") == "Revised." and store.list_notes() == ["p1", "p2"]
        with pytest.raises(InvalidNameError):
            store.write_note("../p1", "x")

    # ---- uploads and attachments -----------------------------------------------------------------

    def test_uploads(self, store: Store) -> None:
        assert store.list_files() == []
        assert store.add_file("paper one.pdf", b"%PDF-1.4 fake").name == "paper one.pdf"
        store.add_file("Müller 2023.pdf", b"x")
        store.add_file("B.pdf", b"b")
        assert store.list_files() == ["B.pdf", "Müller 2023.pdf", "paper one.pdf"]  # code points
        store.add_file("B.pdf", b"replaced")
        assert store.read_file("B.pdf") == b"replaced"
        with store.open_file("paper one.pdf") as handle:
            assert handle.read() == b"%PDF-1.4 fake"
        with pytest.raises(RecordExistsError):
            store.add_file("b.PDF", b"case variant")
        assert store.list_files() == ["B.pdf", "Müller 2023.pdf", "paper one.pdf"]
        assert store.read_file("B.pdf") == b"replaced"
        for bad in ["../x.pdf", ".env", "a/b.pdf"]:
            with pytest.raises(InvalidNameError):
                store.add_file(bad, b"x")
        with pytest.raises(UnknownRecordError):
            store.read_file("missing.pdf")
        with pytest.raises(UnknownRecordError):
            store.open_file("missing.pdf")

    def test_attachments(self, store: Store) -> None:
        assert store.list_attachments() == []
        assert store.add_attachment("notes.txt", b"raw", "the text") == "notes.txt"
        store.add_attachment("aims.md", b"# aims", "aims")
        assert store.list_attachments() == ["aims.md", "notes.txt"]
        assert store.read_attachment_text("notes.txt") == "the text"
        with pytest.raises(RecordExistsError):
            store.add_attachment("notes.txt", b"again", "again")
        assert store.withdraw_attachment("notes.txt") == "001-notes.txt"
        assert store.list_attachments() == ["aims.md"]
        with pytest.raises(UnknownRecordError):
            store.read_attachment_text("notes.txt")
        with pytest.raises(UnknownRecordError):
            store.withdraw_attachment("notes.txt")
        store.add_attachment("notes.txt", b"new", "new text")  # the name is free again
        assert store.withdraw_attachment("notes.txt") == "002-notes.txt"  # never reused

    def test_replacing_an_attachment_keeps_the_earlier_one_as_withdrawn(self, store: Store) -> None:
        store.add_attachment("notes.txt", b"raw", "the text")
        assert store.replace_attachment("notes.txt", b"new", "new text") == "001-notes.txt"
        assert store.list_attachments() == ["notes.txt"]
        assert store.read_attachment_text("notes.txt") == "new text"
        assert store.replace_attachment("notes.txt", b"newer", "newer text") == "002-notes.txt"
        assert store.read_attachment_text("notes.txt") == "newer text"
        with pytest.raises(UnknownRecordError):
            store.replace_attachment("missing.txt", b"x", "x")
        assert store.list_attachments() == ["notes.txt"]

    # ---- report artefacts and the bundle ---------------------------------------------------------

    def test_report_artifacts(self, store: Store) -> None:
        assert store.report_artifact_info("prisma.json") is None
        with pytest.raises(UnknownRecordError):
            store.read_report_artifact("prisma.json")
        with pytest.raises(UnknownRecordError):
            store.read_report_artifact_bytes("availability.zip")
        store.write_report_artifact("prisma.json", '{"identified": 9}')
        store.write_report_artifact("prisma.json", '{"identified": 10}')  # regenerated
        store.write_report_artifact("availability.zip", b"PK\x03\x04\xff")
        store.write_report_artifact("papers.csv", b"id,title\n")  # bytes in, text out
        assert store.read_report_artifact("papers.csv") == "id,title\n"
        assert store.read_report_artifact("prisma.json") == '{"identified": 10}'
        assert store.read_report_artifact_bytes("availability.zip") == b"PK\x03\x04\xff"
        with store.open_report_artifact("availability.zip") as handle:
            assert handle.read() == b"PK\x03\x04\xff"
        with pytest.raises(UnknownRecordError):
            store.open_report_artifact("methods.md")
        info = store.report_artifact_info("availability.zip")
        assert info is not None and (info.name, info.size) == ("availability.zip", 5)
        for bad in ["../../evil.txt", "report.v001.md"]:
            with pytest.raises(ValueError, match="unknown report artefact"):
                store.write_report_artifact(bad, "x")
            with pytest.raises(ValueError):
                store.report_artifact_info(bad)

    def test_layout_files(self, store: Store) -> None:
        store.write_version("protocol", "questions: []\n")
        store.append("decisions", decision())
        store.write_report_artifact("prisma.md", "# PRISMA é\n")
        files = store.layout_files(("decisions.jsonl", "protocol", "reports", "absent"))
        paths = [path for path, _ in files]
        assert paths == ["decisions.jsonl", "protocol/questions.v001.yaml", "reports/prisma.md"]
        assert dict(files)["reports/prisma.md"] == "# PRISMA é\n".encode()
        assert dict(files)["protocol/questions.v001.yaml"] == b"questions: []\n"
        assert dict(files)["decisions.jsonl"].count(b"\n") == 1

    # ---- attempts (H13-4a) -----------------------------------------------------------------------

    def test_branch_copies_the_records_or_refuses(
        self, store_type: type[Store], root: Path, store: Store
    ) -> None:
        store.append("decisions", decision())
        store.append("events", Event(kind="note"))
        before = store.layout_files(("decisions.jsonl", "events.jsonl"))
        try:
            attempt = store.branch("Attempt", "dana", "why")
        except AttemptsNotSupportedError:  # the folder store: nothing is written
            assert store_type.list_projects(root) == ["demo"]
            return
        assert store.layout_files(("decisions.jsonl", "events.jsonl")) == before
        assert attempt.slug != store.slug and attempt.meta.name == "Attempt"
        assert attempt.read("decisions") == store.read("decisions")
        assert attempt.read("events")[:-1] == store.read("events")
        started = attempt.read("events")[-1]
        assert started.kind == ATTEMPT_STARTED and started.data["from"] == "demo"
