"""Text recognition (OCR) for pages that are images (SPEC §7, H13-11).

A scanned paper's PDF holds pictures of its pages and no text. :func:`reader` gives a function
that reads one such page: the page is drawn (pdfplumber already can, with pypdfium2) and handed to
the ``tesseract`` program, image on stdin and text on stdout, so nothing is written to disk and
there is no Python dependency to add. ``tesseract`` is in the server's image; on a machine without
it :func:`reader` gives ``None`` and scans are refused or flagged as before.

:func:`wants_ocr` is the rule for which pages are read this way. OCR text is less certain than
text the PDF holds (a quote may differ from the page by a character), so the pages read by OCR are
recorded on the paper and shown to the person.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from typing import Any

PROGRAM = "tesseract"
LANGS_ENV = "LITERATE_OCR_LANGS"
"""Tesseract's languages, joined by ``+`` (``eng+deu``); each needs its data installed."""
DEFAULT_LANGS = "eng"
DPI = 300
"""The resolution a page is drawn at; Tesseract is built for print at about this."""
PAGE_TIMEOUT = 120
"""Seconds one page may take before it is given up on."""
MAX_PIXELS = 40_000_000
"""The most pixels a page is drawn with: a larger page (a poster, a map, a PDF that declares a huge
page) is drawn at a lower resolution, so drawing it cannot use up the worker's memory."""
MAX_PAGES = 200
"""The most pages of one PDF read by OCR (a scanned book would hold a worker for an hour)."""
MAX_TEXT_CHARS = 200
"""A page with at least this many characters of its own (spaces aside) is not read by OCR."""
MIN_IMAGE_SHARE = 0.5
"""A scanned page is one image over the page: at least this share of its area."""

PageReader = Callable[[Any], str]
"""Reads the text of one pdfplumber page from its picture; raises :class:`OcrError`."""


class OcrError(Exception):
    """Tesseract could not read a page: it failed, timed out or the page could not be drawn."""


def reader() -> PageReader | None:
    """A function that reads a page by OCR, or ``None`` when ``tesseract`` is not installed."""
    program = shutil.which(PROGRAM)
    if program is None:
        return None
    langs = os.environ.get(LANGS_ENV, "").strip() or DEFAULT_LANGS

    def read(page: Any) -> str:
        return read_page(page, program, langs)

    return read


def read_page(page: Any, program: str, langs: str = DEFAULT_LANGS) -> str:
    """The text Tesseract reads from the picture of ``page`` (a pdfplumber page).

    Raises:
        OcrError: the page could not be drawn, or ``program`` failed or took too long.
    """
    try:
        dpi = page_dpi(float(page.width), float(page.height))
        image = page.to_image(resolution=dpi).original.convert("L")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
    except Exception as exc:
        raise OcrError(f"the page could not be drawn: {type(exc).__name__}: {exc}") from exc
    command = [program, "stdin", "stdout", "-l", langs, "--dpi", str(dpi)]
    try:
        done = subprocess.run(
            command, input=buffer.getvalue(), capture_output=True, timeout=PAGE_TIMEOUT, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError(f"text recognition took longer than {PAGE_TIMEOUT} s") from exc
    except OSError as exc:
        raise OcrError(f"{PROGRAM} could not be run: {exc}") from exc
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise OcrError(
            f"{PROGRAM} failed ({done.returncode}): {said[-1] if said else 'no message'}"
        )
    # Tesseract ends each page with a form feed
    return done.stdout.decode("utf-8", errors="replace").replace("\f", "").strip()


def page_dpi(width: float, height: float) -> int:
    """The resolution a page of ``width`` by ``height`` points is drawn at: :data:`DPI`, or less
    for a page that would take more than :data:`MAX_PIXELS` at it."""
    pixels = width * height * (DPI / 72) ** 2
    if pixels <= MAX_PIXELS:
        return DPI
    return max(1, int(DPI * (MAX_PIXELS / pixels) ** 0.5))


def wants_ocr(text: str, images: Sequence[dict[str, Any]], width: float, height: float) -> bool:
    """Whether a page is a picture of text: it has fewer than :data:`MAX_TEXT_CHARS` characters of
    its own (a scan may carry a stamp or a page number as text) and one image covers at least
    :data:`MIN_IMAGE_SHARE` of it. ``images`` are pdfplumber's, with ``x0``/``x1``/``top``/
    ``bottom``; the part of an image off the page does not count."""
    if len("".join(text.split())) >= MAX_TEXT_CHARS or width <= 0 or height <= 0:
        return False
    for image in images:
        across = min(float(image["x1"]), width) - max(float(image["x0"]), 0.0)
        down = min(float(image["bottom"]), height) - max(float(image["top"]), 0.0)
        if across > 0 and down > 0 and across * down >= MIN_IMAGE_SHARE * width * height:
            return True
    return False
