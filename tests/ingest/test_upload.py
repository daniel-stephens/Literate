"""Adding PDFs and the gather.upload checkpoint (issues H2-1b, H2-9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.core.flow import ProjectFlow
from literate.core.jobs import JOB_DONE, JOB_FAILED
from literate.core.machine import ApprovalError, TransitionError
from literate.ingest.ingest import INGEST_DONE
from literate.ingest.upload import UploadError, submit_library, upload_files
from tests.ingest.pdfgen import make_pdf

HUMAN = "dana"


def _pdf(tmp_path: Path, name: str, title: str) -> Path:
    path = tmp_path / "in" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(make_pdf([[title, "Ann Author, Bob Writer", "Abstract", "Text."]]))
    return path


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    return ProjectFlow.create(tmp_path / "projects", "demo", "Demo", "scoping")


def _to_upload(flow: ProjectFlow) -> None:
    flow.approve("project", by=HUMAN)
    flow.store.write_version(
        "protocol", "review_question: Why\nquestions:\n- {id: Q1, text: How}\n"
    )
    flow.start_drafting("scoping")
    flow.submit("scoping")
    flow.approve("scoping", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.upload"


def test_upload_at_gather_upload(flow: ProjectFlow, tmp_path: Path) -> None:
    _to_upload(flow)
    a = _pdf(tmp_path, "a.pdf", "A Study Of Long Documents")
    b = _pdf(tmp_path, "b.pdf", "Another Study Of Reasoning")
    report = upload_files(flow, [a, b], by=HUMAN)
    assert [i.ok for i in report.items] == [True, True] and report.library_size == 2
    assert report.items[0].title == "A Study Of Long Documents"
    assert report.submitted and flow.machine.status == "awaiting_review"
    events = flow.store.read("events")
    submit = [e for e in events if e.kind == "stage.submit"][-1]
    assert submit.stage == "gather.upload" and submit.by == HUMAN
    assert submit.data["summary"] == "2 papers in the library: 2 added, 0 duplicates, 0 failed"
    start = [e for e in events if e.kind == "stage.start_drafting"][-1]
    assert start.stage == "gather.upload" and start.by == HUMAN
    assert len([e for e in events if e.kind == JOB_DONE]) == 2
    assert len([e for e in events if e.kind == INGEST_DONE]) == 2
    # awaiting review: more papers reopen the library as the person and submit it again
    before = len(flow.store.read("events"))
    c = _pdf(tmp_path, "c.pdf", "A Third Study Of Narratives")
    report = upload_files(flow, [a, c], by=HUMAN)
    assert [i.duplicate for i in report.items] == [True, False] and report.library_size == 3
    assert report.submitted and flow.machine.status == "awaiting_review"
    moves = [e for e in flow.store.read("events")[before:] if e.kind.startswith("stage.")]
    assert [(e.kind, e.by) for e in moves] == [
        ("stage.reopen", HUMAN),
        ("stage.submit", HUMAN),
    ]
    assert moves[0].data["note"] == "Adding papers: a.pdf, c.pdf"
    assert flow.machine.send_back_notes("gather.upload") == []
    assert moves[-1].data["summary"].startswith("3 papers in the library: 1 added, 1 duplicates")


def test_a_refused_upload_while_awaiting_review_writes_nothing(
    flow: ProjectFlow, tmp_path: Path
) -> None:
    _to_upload(flow)
    upload_files(flow, [_pdf(tmp_path, "a.pdf", "A Study Of Long Documents")], by=HUMAN)
    before = flow.store.read("events")
    clash = tmp_path / "other" / "a.pdf"  # a different file under a name already used
    clash.parent.mkdir()
    clash.write_bytes(make_pdf([["Something Else Entirely"]]))
    with pytest.raises(UploadError, match="already holds a different file"):
        upload_files(flow, [clash], by=HUMAN)
    assert flow.store.read("events") == before and flow.machine.status == "awaiting_review"


def test_upload_before_scoping_adds_papers_only(flow: ProjectFlow, tmp_path: Path) -> None:
    status = flow.machine.status
    report = upload_files(flow, [_pdf(tmp_path, "a.pdf", "A Study Of Long Documents")], by=HUMAN)
    assert report.library_size == 1 and not report.submitted
    assert flow.machine.current_checkpoint == "project" and flow.machine.status == status


def test_papers_uploaded_early_submit_the_library(flow: ProjectFlow, tmp_path: Path) -> None:
    upload_files(flow, [_pdf(tmp_path, "a.pdf", "A Study Of Long Documents")], by=HUMAN)
    with pytest.raises(TransitionError, match="submitted at gather.upload"):
        submit_library(flow, by=HUMAN)  # still at project
    _to_upload(flow)
    with pytest.raises(ApprovalError):
        submit_library(flow, by="agent")
    before = len(flow.store.read("events"))
    report = submit_library(flow, by=HUMAN)
    assert report.submitted and report.library_size == 1 and report.items == ()
    assert flow.machine.status == "awaiting_review"
    new = flow.store.read("events")[before:]
    assert [(e.kind, e.by) for e in new] == [
        ("stage.start_drafting", HUMAN),
        ("stage.submit", HUMAN),
    ]
    assert new[-1].data["summary"] == "1 paper in the library"
    with pytest.raises(TransitionError, match="already awaits review"):
        submit_library(flow, by=HUMAN)


def test_with_searching_on_an_empty_library_goes_on_to_the_searches(flow: ProjectFlow) -> None:
    # H13-1d: search beside upload, not behind it (searching is on in tests unless marked off)
    _to_upload(flow)
    report = submit_library(flow, by=HUMAN)
    assert report.submitted and report.library_size == 0
    assert flow.machine.status == "awaiting_review"
    flow.approve("gather.upload", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.search"
    assert not [e for e in flow.store.read("events") if e.kind == "gather.skipped"]


def test_an_empty_library_is_not_approved_once_searching_is_switched_off(
    flow: ProjectFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    # submitted empty with searching on; the server came back with it off before the approval
    _to_upload(flow)
    submit_library(flow, by=HUMAN)
    monkeypatch.setenv("LITERATE_SEARCH", "off")
    with pytest.raises(TransitionError, match="library is empty and searching is switched off"):
        flow.approve("gather.upload", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.upload"
    assert flow.machine.status == "awaiting_review"
    monkeypatch.setenv("LITERATE_SEARCH", "on")
    flow.approve("gather.upload", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.search"


@pytest.mark.search_off
def test_an_empty_library_is_not_submitted(flow: ProjectFlow) -> None:
    _to_upload(flow)
    before = flow.store.read("events")
    with pytest.raises(UploadError, match="library is empty"):
        submit_library(flow, by=HUMAN)
    assert flow.store.read("events") == before and flow.machine.status == "not_started"


def test_failures_are_reported(flow: ProjectFlow, tmp_path: Path) -> None:
    _to_upload(flow)
    bad = tmp_path / "in" / "bad.pdf"
    bad.parent.mkdir(exist_ok=True)
    bad.write_bytes(b"not a pdf")
    report = upload_files(flow, [bad], by=HUMAN)
    assert report.failed == 1 and report.items[0].error is not None
    assert "PdfReadError" in report.items[0].error
    assert not report.submitted and flow.machine.status == "drafting"  # nothing to review yet
    assert len([e for e in flow.store.read("events") if e.kind == JOB_FAILED]) == 1
    good = _pdf(tmp_path, "good.pdf", "A Study Of Long Documents")
    report = upload_files(flow, [good, bad], by=HUMAN)
    assert report.submitted and report.failed == 1
    summary = [e for e in flow.store.read("events") if e.kind == "stage.submit"][-1].data["summary"]
    assert summary == "1 papers in the library: 1 added, 0 duplicates, 1 failed"


def test_paths_are_checked_before_anything_is_written(flow: ProjectFlow, tmp_path: Path) -> None:
    _to_upload(flow)
    events = len(flow.store.read("events"))
    a = _pdf(tmp_path, "a.pdf", "A Study Of Long Documents")
    other = tmp_path / "other"
    other.mkdir()
    same_name = other / "a.pdf"
    same_name.write_bytes(make_pdf([["Different Content Entirely Here"]]))
    bad_name = tmp_path / "in" / "_hidden.pdf"
    bad_name.write_bytes(b"x")
    for paths, message in (
        ([a, tmp_path / "missing.pdf"], "cannot read"),
        ([a, same_name], "two files are named"),
        ([a, bad_name], "_hidden.pdf"),
        ([], "no files"),
    ):
        with pytest.raises(UploadError, match=message):
            upload_files(flow, paths, by=HUMAN)
    assert flow.store.list_files() == [] and len(flow.store.read("events")) == events
    upload_files(flow, [a], by=HUMAN)
    with pytest.raises(UploadError, match="already holds a different file"):
        upload_files(flow, [same_name], by=HUMAN)


def test_only_a_person_uploads(flow: ProjectFlow, tmp_path: Path) -> None:
    with pytest.raises(ApprovalError):
        upload_files(flow, [_pdf(tmp_path, "a.pdf", "A Study Of Long Documents")], by="agent")
    assert flow.store.list_files() == []


def test_names_that_differ_only_in_case(flow: ProjectFlow, tmp_path: Path) -> None:
    lower = _pdf(tmp_path, "a.pdf", "A Study Of Long Documents")
    upper_dir = tmp_path / "upper"
    upper_dir.mkdir()
    upper = upper_dir / "A.pdf"
    upper.write_bytes(make_pdf([["A Different Study Of Reasoning"]]))
    with pytest.raises(UploadError, match="ignoring case"):
        upload_files(flow, [lower, upper], by=HUMAN)
    assert flow.store.list_files() == []
    upload_files(flow, [lower], by=HUMAN)
    with pytest.raises(UploadError, match="files/a.pdf already holds a different file"):
        upload_files(flow, [upper], by=HUMAN)
    same = upper_dir / "A.PDF"
    same.write_bytes(lower.read_bytes())
    report = upload_files(flow, [same], by=HUMAN)  # same bytes: reused under the stored name
    assert report.items[0].file == "a.pdf" and report.items[0].duplicate
    assert flow.store.list_files() == ["a.pdf"]


def test_the_ingest_runner_calls_after_job_on_its_worker(flow: ProjectFlow, tmp_path: Path) -> None:
    """The upload's own runner gets the server's hook (#489 R2-2): once per file, on the worker."""
    import threading

    from literate.ingest.upload import upload_data

    _to_upload(flow)
    threads: list[str] = []
    uploads = [(f"{n}.pdf", _pdf(tmp_path, n, f"Paper {n}").read_bytes()) for n in ("a", "b")]
    report = upload_data(
        flow, uploads, by=HUMAN, after_job=lambda: threads.append(threading.current_thread().name)
    )
    assert [item.ok for item in report.items] == [True, True]
    assert threads == ["literate-jobs", "literate-jobs"]
