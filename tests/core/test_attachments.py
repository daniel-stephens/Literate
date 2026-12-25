"""The person's own documents for scoping: kept apart from the library, read by the agents."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest

from literate.core.attachments import (
    ADDED,
    REMOVED,
    AttachmentError,
    add_attachment,
    attachments_text,
    extract_text,
    list_attachments,
    remove_attachment,
)
from literate.core.machine import ApprovalError
from literate.core.store import ProjectStore, RecordExistsError, UnknownRecordError
from tests.ingest.pdfgen import make_pdf


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore.create(tmp_path, "demo", name="Demo", review_type="scoping")


def _docx(*paragraphs: str) -> bytes:
    """A minimal Word document; a tab is ``\\t`` and a line break ``\\n`` inside a paragraph."""
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def run(text: str) -> str:
        out = []
        for i, line in enumerate(text.split("\n")):
            if i:
                out.append("<w:br/>")
            for j, piece in enumerate(line.split("\t")):
                if j:
                    out.append("<w:tab/>")
                out.append(f"<w:t>{piece}</w:t>")
        return "<w:r>" + "".join(out) + "</w:r>"

    body = "".join(f"<w:p>{run(p)}</w:p>" for p in paragraphs)
    xml = f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def test_text_and_markdown_are_kept_apart_from_the_library(store: ProjectStore) -> None:
    added = add_attachment(store, "notes.md", b"\xef\xbb\xbf# Aim\nNarrative QA.", by="dana")
    assert added.name == "notes.md" and added.chars == len("# Aim\nNarrative QA.")
    add_attachment(store, "plan.txt", b"Two cohorts.", by="dana")
    assert [a.name for a in list_attachments(store)] == ["notes.md", "plan.txt"]
    assert store.list_files() == [] and store.list_papers() == []
    assert [(e.kind, e.by, e.data) for e in store.read("events") if e.kind == ADDED] == [
        (ADDED, "dana", {"name": "notes.md", "chars": 19}),
        (ADDED, "dana", {"name": "plan.txt", "chars": 12}),
    ]


def test_a_word_document_keeps_paragraphs_tabs_and_breaks() -> None:
    data = _docx("Research question", "Population:\tadults", "line one\nline two")
    assert extract_text("proposal.docx", data) == (
        "Research question\nPopulation:\tadults\nline one\nline two"
    )


def test_a_pdf_keeps_its_page_markers() -> None:
    text = extract_text("protocol.PDF", make_pdf([["Aims of the review"], ["Methods"]]))
    assert text.startswith("[page 1]\nAims of the review") and "[page 2]\nMethods" in text


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("slides.pptx", b"x", "not a type that can be attached"),
        ("empty.txt", b"", "empty.txt is empty"),
        ("blank.md", b"  \n ", "has no text to read"),
        ("scan.pdf", make_pdf([[], []]), "a scanned PDF needs text recognition"),
        ("broken.pdf", b"%PDF-1.4 nothing", "broken.pdf cannot be read"),
        ("fake.docx", b"not a zip", "cannot be read as a Word document"),
    ],
)
def test_unusable_files_are_refused_and_nothing_is_written(
    store: ProjectStore, name: str, data: bytes, reason: str
) -> None:
    with pytest.raises(AttachmentError, match=reason):
        add_attachment(store, name, data, by="dana")
    assert store.list_attachments() == []
    assert not [e for e in store.read("events") if e.kind == ADDED]


def test_only_a_person_attaches_or_removes(store: ProjectStore) -> None:
    with pytest.raises(ApprovalError):
        add_attachment(store, "notes.md", b"x", by="agent")
    add_attachment(store, "notes.md", b"x", by="dana")
    with pytest.raises(ApprovalError):
        remove_attachment(store, "notes.md", by="agent")
    assert store.list_attachments() == ["notes.md"]


def test_remove_and_replace(store: ProjectStore) -> None:
    add_attachment(store, "notes.md", b"first", by="dana")
    add_attachment(store, "notes.md", b"second version", by="dana")
    assert store.read_attachment_text("notes.md") == "second version"
    # the replaced one is kept, and the event says where
    assert store.read("events")[-1].data == {
        "name": "notes.md",
        "chars": 14,
        "replaced": "001-notes.md",
    }
    assert (store.path / "attachments" / "withdrawn" / "001-notes.md").read_bytes() == b"first"
    remove_attachment(store, "notes.md", by="dana")
    assert store.list_attachments() == [] and attachments_text(store) is None
    event = store.read("events")[-1]
    assert event.kind == REMOVED and event.data == {"name": "notes.md", "kept_as": "002-notes.md"}
    # never deleted: what the agents were given stays on record
    withdrawn = store.path / "attachments" / "withdrawn"
    assert (withdrawn / "002-notes.md").read_bytes() == b"second version"
    assert (withdrawn / "002-notes.md.txt").read_text() == "second version"
    with pytest.raises(UnknownRecordError):
        remove_attachment(store, "notes.md", by="dana")


def test_the_agents_text_is_capped_and_says_so(store: ProjectStore) -> None:
    add_attachment(store, "a.txt", b"a" * 30, by="dana")
    add_attachment(store, "b.txt", b"b" * 30, by="dana")
    add_attachment(store, "c.txt", b"c", by="dana")
    text = attachments_text(store, limit=40)
    assert text is not None
    assert "## a.txt\n" + "a" * 30 in text
    assert "## b.txt\n" + "b" * 10 + "\n[… cut: the documents are longer" in text
    assert "## c.txt\n[not shown" in text


def test_a_text_file_withdrawn_twice_keeps_both_copies(store: ProjectStore) -> None:
    for version in (b"one", b"two", b"three"):
        add_attachment(store, "notes.txt", version, by="dana")
        remove_attachment(store, "notes.txt", by="dana")
    withdrawn = store.path / "attachments" / "withdrawn"
    assert [(withdrawn / f"00{n}-notes.txt").read_bytes() for n in (1, 2, 3)] == [
        b"one",
        b"two",
        b"three",
    ]
    assert (withdrawn / "003-notes.txt.txt").read_text() == "three"
    kept = [e.data["kept_as"] for e in store.read("events") if e.kind == REMOVED]
    assert kept == ["001-notes.txt", "002-notes.txt", "003-notes.txt"]


def test_the_name_is_normalised_everywhere(store: ProjectStore) -> None:
    decomposed = "re\u0301sume\u0301.md"  # é as e + combining accent
    added = add_attachment(store, decomposed, b"cv", by="dana")
    assert added.name == "r\u00e9sum\u00e9.md" == store.list_attachments()[0]
    assert store.read("events")[-1].data["name"] == added.name
    assert remove_attachment(store, decomposed, by="dana") == added.name
    assert store.read("events")[-1].data == {"name": added.name, "kept_as": f"001-{added.name}"}


def test_the_store_never_overwrites_a_listed_attachment(store: ProjectStore) -> None:
    store.add_attachment("notes.md", b"first", "first")
    with pytest.raises(RecordExistsError, match="withdraw it first"):
        store.add_attachment("notes.md", b"second", "second")
    assert store.read_attachment_text("notes.md") == "first"


def test_a_nul_in_an_attachments_text_is_dropped(store: ProjectStore) -> None:
    add_attachment(store, "utf16.txt", "Aim".encode("utf-16-le"), by="dana")
    assert store.read_attachment_text("utf16.txt") == "Aim"
    assert extract_text("a.md", b"x\x00y") == "xy"


def test_a_refused_replacement_keeps_the_listed_attachment(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_attachment(store, "notes.md", b"first", by="dana")
    monkeypatch.setattr("literate.core.attachments.extract_text", lambda name, data: "a\x00b")
    with pytest.raises(AttachmentError, match="NUL"):
        add_attachment(store, "notes.md", b"second", by="dana")
    assert store.list_attachments() == ["notes.md"]
    assert store.read_attachment_text("notes.md") == "first"


@pytest.mark.parametrize(
    ("step", "nth"),
    [
        ("write", 1),  # the new text cannot be written
        ("write", 2),  # the new file cannot be written
        ("rename", 1),  # the earlier text cannot be withdrawn
        ("rename", 2),  # the earlier file cannot be withdrawn, its text already has been
        ("replace", 1),  # the new text cannot be put in place
        ("replace", 2),  # the new file cannot be put in place
        ("fsync", 1),  # everything is in place and the withdrawn folder cannot be flushed
        ("fsync", 3),  # ... nor the files folder
    ],
)
def test_a_failed_replacement_leaves_the_earlier_attachment_listed(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch, step: str, nth: int
) -> None:
    """#482: a disk failure at any step of a replacement must leave the earlier attachment
    listed with its text, never neither listed nor one without its text."""
    from literate.core import store as store_module

    add_attachment(store, "notes.md", b"first", by="dana")
    events = len(store.read("events"))
    calls = {"write": 0, "rename": 0, "replace": 0, "fsync": 0}
    real = {
        "write": store_module._write_temp,
        "rename": Path.rename,
        "replace": store_module.os.replace,
        "fsync": store_module._fsync_dir,
    }

    def failing_at(kind: str) -> Any:
        def call(*args: Any, **kw: Any) -> Any:
            calls[kind] += 1
            if kind == step and calls[kind] == nth:  # this once; the rollback's calls go through
                raise OSError("the disk went away")
            return real[kind](*args, **kw)

        return call

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "_write_temp", failing_at("write"))
        patch.setattr(Path, "rename", failing_at("rename"))
        patch.setattr(store_module.os, "replace", failing_at("replace"))
        patch.setattr(store_module, "_fsync_dir", failing_at("fsync"))
        with pytest.raises(OSError, match="the disk went away"):
            add_attachment(store, "notes.md", b"second version", by="dana")
    assert calls[step] >= nth  # the step was reached
    assert store.list_attachments() == ["notes.md"]
    assert store.read_attachment_text("notes.md") == "first"  # the earlier one, text and file
    assert (store.path / "attachments" / "files" / "notes.md").read_bytes() == b"first"
    assert len(store.read("events")) == events  # no "added" event for what was not added
    left = [p.name for p in (store.path / "attachments").rglob("*") if p.is_file()]
    assert sorted(left) == ["notes.md", "notes.md.txt"]  # no temporary or withdrawn copy left
    add_attachment(store, "notes.md", b"second version", by="dana")  # and it works afterwards
    assert store.read_attachment_text("notes.md") == "second version"
    assert (store.path / "attachments" / "withdrawn" / "001-notes.md").read_bytes() == b"first"
