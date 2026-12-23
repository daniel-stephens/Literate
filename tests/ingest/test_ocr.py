"""OCR for scanned pages (H13-11c, #578): which pages are read, what is kept, what is reported."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from literate.core.store import ProjectStore
from literate.ingest import ocr
from literate.ingest.ingest import IngestError, ingest_file
from literate.ingest.pdf import NoTextError, extract_pages
from tests.ingest.pdfgen import join_pdfs, make_pdf, make_scanned_pdf

PROSE = [
    "Retrieval improves the answers of language models",
    "We study forty systems and report what changed",
    "The effect holds across the three benchmarks we tried",
]
TEXT_PAGE = [
    f"Line {n} of a page that the file holds as text, with words enough." for n in range(8)
]
REQUIRE_ENV = "LITERATE_REQUIRE_OCR"
"""Set in CI and in the image check: there the real test must run, not be skipped."""
needs_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None and not os.environ.get(REQUIRE_ENV),
    reason="tesseract is not installed on this machine",
)


def _fake(
    text: str = "words read from the picture of the page",
) -> tuple[ocr.PageReader, list[int]]:
    seen: list[int] = []

    def read(page: Any) -> str:
        seen.append(page.page_number)
        return text

    return read, seen


def _image(x0: float, top: float, x1: float, bottom: float) -> dict[str, Any]:
    return {"x0": x0, "top": top, "x1": x1, "bottom": bottom}


def test_which_pages_are_pictures_of_text() -> None:
    full = [_image(0, 0, 612, 792)]
    assert ocr.wants_ocr("", full, 612, 792)
    assert ocr.wants_ocr("Downloaded from a library on 3 May", full, 612, 792)  # a stamp
    assert not ocr.wants_ocr("word " * 60, full, 612, 792)  # the page has its own text
    assert not ocr.wants_ocr("", [], 612, 792)  # a blank page
    assert not ocr.wants_ocr("", [_image(100, 100, 300, 300)], 612, 792)  # a small figure
    # two small images do not add up to a scan, and the part off the page does not count
    assert not ocr.wants_ocr("", [_image(0, 0, 300, 300), _image(300, 300, 612, 600)], 612, 792)
    assert not ocr.wants_ocr("", [_image(500, 0, 1500, 792)], 612, 792)
    assert not ocr.wants_ocr("", full, 0, 0)


def test_a_scan_is_read_page_by_page() -> None:
    read, seen = _fake()
    extraction = extract_pages(make_scanned_pdf([PROSE, PROSE]), read)
    assert seen == [1, 2]
    assert extraction.ocr_pages == [1, 2]
    assert [page.text for page in extraction.pages] == [
        "words read from the picture of the page"
    ] * 2
    assert extraction.warnings == []


def test_text_pages_keep_their_text_and_only_scans_are_read() -> None:
    read, seen = _fake()
    data = join_pdfs(make_pdf([TEXT_PAGE, []]), make_scanned_pdf([PROSE]))
    extraction = extract_pages(data, read)
    assert seen == [3]  # not the text page, not the blank page
    assert extraction.ocr_pages == [3]
    assert extraction.pages[0].text.startswith("Line 0 of a page")
    assert extraction.pages[1].text == ""
    assert extraction.pages[2].text == "words read from the picture of the page"


def test_ocr_that_finds_nothing_more_changes_nothing() -> None:
    read, _ = _fake("")
    data = join_pdfs(make_pdf([TEXT_PAGE]), make_scanned_pdf([PROSE]))
    extraction = extract_pages(data, read)
    assert extraction.ocr_pages == []
    assert extraction.pages[1].text == ""


def test_a_page_ocr_fails_on_is_reported_and_the_rest_is_kept() -> None:
    def read(page: Any) -> str:
        if page.page_number == 2:
            raise ocr.OcrError("text recognition took longer than 120 s")
        return "words read from the picture"

    data = join_pdfs(make_pdf([TEXT_PAGE]), make_scanned_pdf([PROSE, PROSE]))
    extraction = extract_pages(data, read)
    assert extraction.ocr_pages == [3]
    assert extraction.pages[1].text == ""
    assert extraction.warnings == ["ocr: page 2: OcrError: text recognition took longer than 120 s"]


def test_no_more_than_the_limit_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("literate.ingest.pdf.MAX_OCR_PAGES", 2)
    read, seen = _fake()
    extraction = extract_pages(make_scanned_pdf([PROSE] * 5), read)
    assert seen == [1, 2] and extraction.ocr_pages == [1, 2]
    assert extraction.warnings == [
        "ocr: 3 scanned pages were not read: text recognition stops after 2 pages"
    ]


def test_why_a_pdf_has_no_text() -> None:
    scan = make_scanned_pdf([PROSE])
    with pytest.raises(NoTextError, match="text recognition \\(Tesseract\\) is not installed"):
        extract_pages(scan)
    read, _ = _fake("")
    with pytest.raises(NoTextError, match="found none on the scanned page either"):
        extract_pages(scan, read)
    with pytest.raises(NoTextError, match="not scanned images"):
        extract_pages(make_pdf([[]]), read)


def test_no_reader_without_the_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert ocr.reader() is None


def test_ingest_without_tesseract_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "reader", lambda: None)
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    store.add_file("scan.pdf", make_scanned_pdf([PROSE]))
    with pytest.raises(IngestError, match="Tesseract\\) is not installed"):
        ingest_file(store, "scan.pdf")
    assert store.read("events")[-1].kind == "ingest.failed"


def test_ingest_records_the_pages_read_by_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read, _ = _fake("A study of retrieval\n" + "words read from the picture of the page " * 20)
    monkeypatch.setattr(ocr, "reader", lambda: read)
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    store.add_file("mixed.pdf", join_pdfs(make_pdf([TEXT_PAGE]), make_scanned_pdf([PROSE])))
    paper = ingest_file(store, "mixed.pdf").paper
    assert paper.ocr_pages == [2]
    assert paper.text_problems == []
    assert store.read_paper(paper.id).ocr_pages == [2]
    event = store.read("events")[-1]
    assert event.kind == "ingest.done" and event.data["ocr_pages"] == [2]


def test_a_page_ocr_fails_on_is_flagged_as_a_page_without_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(page: Any) -> str:
        raise ocr.OcrError("tesseract failed (1): no message")

    monkeypatch.setattr(ocr, "reader", lambda: read)
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    store.add_file("mixed.pdf", join_pdfs(make_pdf([TEXT_PAGE]), make_scanned_pdf([PROSE, PROSE])))
    paper = ingest_file(store, "mixed.pdf").paper
    assert paper.ocr_pages == []
    # as before OCR: pages without text, not pages that "could not be read at all"
    assert paper.text_problems == ["2 pages have no text out of 3: they may be scanned images."]
    assert len(store.read("events")[-1].data["warnings"]) == 2


def test_a_very_large_page_is_drawn_at_a_lower_resolution() -> None:
    assert ocr.page_dpi(612, 792) == ocr.DPI  # US Letter
    assert ocr.page_dpi(2384, 3370) < ocr.DPI  # A0
    for width, height in [(2384, 3370), (14400, 14400)]:
        dpi = ocr.page_dpi(width, height)
        assert width * height * (dpi / 72) ** 2 <= ocr.MAX_PIXELS
    assert ocr.page_dpi(1e7, 1e7) == 1


class _Page:
    """A page that draws as a small white picture."""

    width, height = 612.0, 792.0

    def to_image(self, resolution: int) -> Any:
        from PIL import Image

        class Drawn:
            original = Image.new("RGB", (40, 40), "white")

        return Drawn()


def test_tesseract_failures_are_ocr_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **kwargs: Any) -> Any:
        assert command == ["tess", "stdin", "stdout", "-l", "eng+deu", "--dpi", "300"]
        assert kwargs["input"].startswith(b"\x89PNG") and kwargs["timeout"] == ocr.PAGE_TIMEOUT
        return subprocess.CompletedProcess(command, 1, b"", b"warning\nno such language: deu\n")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ocr.OcrError, match="failed \\(1\\): no such language: deu"):
        ocr.read_page(_Page(), "tess", "eng+deu")

    def slow(command: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(ocr.OcrError, match="took longer than 120 s"):
        ocr.read_page(_Page(), "tess")

    def gone(command: list[str], **kwargs: Any) -> Any:
        raise FileNotFoundError("tess")

    monkeypatch.setattr(subprocess, "run", gone)
    with pytest.raises(ocr.OcrError, match="could not be run"):
        ocr.read_page(_Page(), "tess")
    with pytest.raises(ocr.OcrError, match="could not be drawn"):
        ocr.read_page(object(), "tess")


def test_the_reader_uses_the_languages_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> Any:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b"some words\n\x0c", b"")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/tesseract")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv(ocr.LANGS_ENV, "eng+fra")
    read = ocr.reader()
    assert read is not None and read(_Page()) == "some words"
    assert calls[0][:5] == ["/usr/bin/tesseract", "stdin", "stdout", "-l", "eng+fra"]


@needs_tesseract
def test_a_real_scan_is_ingested_with_tesseract(tmp_path: Path) -> None:
    """The real program, on a picture of three lines: run in CI and in the image."""
    store = ProjectStore.create(tmp_path, "demo", "Demo", "scoping")
    store.add_file("scan.pdf", make_scanned_pdf([PROSE, PROSE]))
    paper = ingest_file(store, "scan.pdf").paper
    assert paper.ocr_pages == [1, 2] and paper.page_count == 2
    pages = store.read_pages(paper.id)
    for line in PROSE:
        assert line in pages[0].text and line in pages[1].text
    assert paper.title.startswith(PROSE[0])  # the title is read from the OCR text
