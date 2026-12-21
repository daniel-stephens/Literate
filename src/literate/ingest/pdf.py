"""Page-numbered text from a PDF (SPEC §3.7), with pdfplumber.

Ported from the prototype's ``documents/services/ingestion_service.py``
(``_extract_text_from_pdf``): the same error classes, but the text is built from pdfplumber's words
(below) rather than ``extract_text``, and it is kept per
page (``[PageText(page=1, text=…), …]``) so every quote can cite its page (SPEC §2 rule 2), pages
with no text keep their number, and a page that fails is reported instead of silently skipped.

A page's text is built from its words (:func:`page_text`): words are split at a gap of
:data:`X_TOLERANCE` points, since PDFs often separate words by kerning rather than a space, and a
two-column page (:func:`find_gutter`) is read column by column, with full-width lines (a title, a
wide caption) kept in place between the column blocks. Rotated text, such as arXiv's side stamp
(``arXiv:2502.07747v1 [cs.CL] 11 Feb 2025``), is kept out of the body and read in its own order
(:func:`rotated_lines`): margin text first on the page, other rotated text after the body.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pdfplumber

from literate.core.models import PageText
from literate.core.nul import strip_nul

PDF_MAGIC = b"%PDF-"
MAGIC_WINDOW = 1024
"""The ``%PDF-`` header may follow a little junk; readers look this far."""
X_TOLERANCE = 1.5
"""The horizontal gap, in points, that starts a new word (pdfplumber's default of 3 runs words
together in papers that separate them by kerning)."""
LINE_TOLERANCE = 3.0
"""Words whose tops differ by less than this many points are on one line."""
GUTTER_HALF_WIDTH = 3.0
"""Half the width of the strip that must stay (almost) empty between two columns."""
MIN_WORDS_FOR_COLUMNS = 40
"""A page with fewer words is read as one column."""
MAX_GUTTER_LINES = 0.4
"""At most this share of a page's lines may cross the gutter of a two-column page."""
MIN_COLUMN_SHARE = 0.25
"""Each column holds at least this share of the page's words."""

Word = dict[str, Any]
"""A pdfplumber word: ``text``, ``x0``, ``x1``, ``top`` and more."""


class PdfReadError(Exception):
    """The file is empty, not a PDF, corrupt or encrypted."""


class NoTextError(Exception):
    """The PDF opened but no page has text (for example a scanned paper without OCR)."""


@dataclass(frozen=True)
class Extraction:
    """The page map of one PDF and what went wrong on single pages."""

    pages: list[PageText]
    warnings: list[str] = field(default_factory=list)
    """One line per page whose text could not be extracted (that page's text is empty)."""


def extract_pages(data: bytes) -> Extraction:
    """Extract the text of every page, numbered from 1, empty pages included.

    Raises:
        PdfReadError: empty, not a PDF, corrupt, encrypted or without pages.
        NoTextError: no page has any text.
    """
    if not data:
        raise PdfReadError("the file is empty")
    if PDF_MAGIC not in data[:MAGIC_WINDOW]:
        raise PdfReadError("not a PDF (no %PDF- header)")
    pages: list[PageText] = []
    warnings: list[str] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if not pdf.pages:
                raise PdfReadError("the PDF has no pages")
            for number, page in enumerate(pdf.pages, start=1):
                try:
                    upright = page.filter(_is_upright)
                    words = upright.extract_words(x_tolerance=X_TOLERANCE)
                    body = page_text(words, page.width, origin=float(page.bbox[0]))
                    rotated = [c for c in page.chars if not _is_upright(c)]
                    margin, inner = rotated_lines(rotated, _extent(words))
                    text = "\n".join(part for part in [*margin, body, *inner] if part)
                except Exception as exc:  # one bad page must not lose the paper; it is reported
                    warnings.append(f"page {number}: {type(exc).__name__}: {exc}")
                    text = ""
                pages.append(PageText(page=number, text=strip_nul(text)))
    except PdfReadError:
        raise
    except Exception as exc:
        if _is_encryption_error(exc):
            raise PdfReadError("the PDF is password-protected or encrypted") from exc
        raise PdfReadError(f"cannot read the PDF: {type(exc).__name__}: {exc}") from exc
    if not any(page.text.strip() for page in pages):
        raise NoTextError(
            f"no text on any of {len(pages)} pages; it may be scanned images without OCR"
        )
    return Extraction(pages=pages, warnings=warnings)


def page_text(words: Sequence[Word], width: float, origin: float = 0.0) -> str:
    """The text of one page from its words: lines top to bottom, columns one after the other.

    ``origin`` is the page's left edge in the words' coordinates (pdfplumber offsets words by the
    MediaBox's ``x0``, so a page whose box does not start at 0 has its words shifted by it).

    On a two-column page (:func:`find_gutter`), each run of lines that do not cross the gutter is
    emitted as its left column, then its right column; a line that crosses it is emitted where it
    stands. Words are joined by a space and lines by a newline.
    """
    lines = _lines(words)
    gutter = find_gutter(words, width, len(lines), origin)
    if gutter is None:
        return "\n".join(_joined(line) for line in lines)
    out: list[str] = []
    left: list[str] = []
    right: list[str] = []
    for line in lines:
        if any(_crosses(word, gutter) for word in line):
            out += left + right + [_joined(line)]
            left, right = [], []
            continue
        left_words = [w for w in line if w["x1"] <= gutter]
        right_words = [w for w in line if w["x0"] >= gutter]
        if left_words:
            left.append(_joined(left_words))
        if right_words:
            right.append(_joined(right_words))
    return "\n".join(out + left + right)


def find_gutter(
    words: Sequence[Word], width: float, line_count: int, origin: float = 0.0
) -> float | None:
    """The x of the gap between two columns, or ``None`` for a single-column page.

    The candidate is the whole-point x between 40% and 60% of the page width (from ``origin``)
    whose strip of ``2 * GUTTER_HALF_WIDTH`` points the fewest words overlap. It is a gutter when at
    most :data:`MAX_GUTTER_LINES` of the lines cross it (a single column crosses it on most lines,
    a second column almost never) and each side holds :data:`MIN_COLUMN_SHARE` of the words.
    """
    if len(words) < MIN_WORDS_FOR_COLUMNS or line_count == 0:
        return None
    candidates = range(int(origin + width * 0.4), int(origin + width * 0.6) + 1)
    hits, x = min((sum(1 for w in words if _crosses(w, c)), float(c)) for c in candidates)
    left = sum(1 for w in words if w["x1"] <= x - GUTTER_HALF_WIDTH)
    right = sum(1 for w in words if w["x0"] >= x + GUTTER_HALF_WIDTH)
    share = MIN_COLUMN_SHARE * len(words)
    if hits <= MAX_GUTTER_LINES * line_count and left >= share and right >= share:
        return x
    return None


def rotated_lines(
    chars: Sequence[Word], body: tuple[float, float] | None = None
) -> tuple[list[str], list[str]]:
    """The text of rotated characters: ``(margin lines, other lines)``, one line per vertical run.

    A run is the characters within :data:`LINE_TOLERANCE` points of one x. Text turned
    counter-clockwise (its matrix's second entry is positive, as in arXiv's stamp) reads from the
    bottom up, and its lines run left to right; text turned clockwise reads from the top down, and
    its lines run right to left. Within a run, a gap of more than :data:`X_TOLERANCE` points along
    the reading direction starts a new word, as for upright text; whitespace is collapsed. A run
    lies in the margin when it is wholly left or right of ``body``, the x-extent of the page's
    upright words (every run does when there is none): margin lines go before the body, the
    others (a turned figure label, a sideways table) after it.
    """
    runs: list[list[Word]] = []
    for char in sorted(chars, key=lambda c: c["x0"]):
        if runs and abs(runs[-1][0]["x0"] - char["x0"]) < LINE_TOLERANCE:
            runs[-1].append(char)
        else:
            runs.append([char])
    placed: list[tuple[bool, bool, float, str]] = []  # margin?, upward?, x, text
    for run in runs:
        upward = sum(1 for c in run if _turned_counter_clockwise(c)) * 2 >= len(run)
        line = _run_text(run, upward)
        if not line:
            continue
        left = min(float(c["x0"]) for c in run)
        right = max(float(c["x1"]) for c in run)
        margin = body is None or right <= body[0] or left >= body[1]
        placed.append((margin, upward, left, line))
    ordered = sorted(placed, key=lambda r: (not r[1], r[2] if r[1] else -r[2]))
    margin_lines = [text for is_margin, _, _, text in ordered if is_margin]
    other_lines = [text for is_margin, _, _, text in ordered if not is_margin]
    return margin_lines, other_lines


def _run_text(run: Sequence[Word], upward: bool) -> str:
    """One run's characters in reading order, a space at each gap wider than X_TOLERANCE."""
    ordered = sorted(run, key=lambda c: -c["top"] if upward else c["top"])
    parts: list[str] = []
    previous: Word | None = None
    for char in ordered:
        if previous is not None:
            gap = previous["top"] - char["bottom"] if upward else char["top"] - previous["bottom"]
            if gap > X_TOLERANCE:
                parts.append(" ")
        parts.append(str(char["text"]))
        previous = char
    return " ".join("".join(parts).split())


def _extent(words: Sequence[Word]) -> tuple[float, float] | None:
    """The x-extent of ``words``, or ``None`` when there are none."""
    if not words:
        return None
    return min(float(w["x0"]) for w in words), max(float(w["x1"]) for w in words)


def _is_upright(obj: Word) -> bool:
    """Whether a page object is not a rotated character (everything but chars counts as upright)."""
    return obj.get("object_type") != "char" or bool(obj.get("upright", True))


def _turned_counter_clockwise(char: Word) -> bool:
    matrix = char.get("matrix") or (1, 0, 0, 1, 0, 0)
    return float(matrix[1]) > 0


def _crosses(word: Word, x: float) -> bool:
    return bool(word["x0"] < x + GUTTER_HALF_WIDTH and word["x1"] > x - GUTTER_HALF_WIDTH)


def _lines(words: Sequence[Word]) -> list[list[Word]]:
    """Words grouped into lines by ``top`` (within :data:`LINE_TOLERANCE`), each left to right."""
    lines: list[list[Word]] = []
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if lines and abs(lines[-1][0]["top"] - word["top"]) < LINE_TOLERANCE:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _joined(words: Sequence[Word]) -> str:
    return " ".join(str(w["text"]) for w in words)


def _is_encryption_error(exc: BaseException) -> bool:
    """Whether ``exc`` or its causes are pdfminer's password or encryption errors.

    pdfminer raises ``PDFPasswordIncorrect`` (often with an empty message) or
    ``PDFEncryptionError``; pdfplumber may wrap them. The class names are checked along the cause
    chain, and the message as a fallback.
    """
    seen: BaseException | None = exc
    while seen is not None:
        name = type(seen).__name__.lower()
        text = str(seen).lower()
        if "password" in name or "encrypt" in name or "password" in text or "encrypt" in text:
            return True
        seen = seen.__cause__ or seen.__context__
    return False
