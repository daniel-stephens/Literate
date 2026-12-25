"""The difficult-PDF eval (SPEC §6, H13-13c): extraction quality on a scan, two columns and a table.

Three small PDFs are made here, in memory, from known text (:data:`FIXTURES`): a scanned page (the
text drawn as a picture, with no text layer), a two-column page and a page with a table. The eval
reads each through the ingest pipeline (:func:`~literate.ingest.pdf.extract_pages` with
:func:`~literate.ingest.ocr.reader`, the text layer and then OCR, as an upload is read) and
scores it against its truth: a character-level similarity (:func:`similarity`) and whether the
truth's lines come out in their order (:func:`in_order`: the left column before the right, the
table's cells row by row). No model is called. Without ``tesseract`` the scan is skipped, with
the reason, and the other two are still scored. ``scripts/make_eval_pdfs.py`` writes the same
files to a folder to look at.
"""

from __future__ import annotations

import io
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher

from pydantic import BaseModel, ConfigDict

from literate.ingest import ocr
from literate.ingest.pdf import NoTextError, PdfReadError, extract_pages

MIN_SIMILARITY = 0.9
"""The similarity a file must reach to pass (decisions/651.md)."""

_LEFT = [
    "Long documents test whether a model can keep",
    "track of facts spread over many pages. We",
    "build a benchmark of detective stories in",
    "which the culprit is named only at the end.",
]
_RIGHT = [
    "Each story is split into chapters, and the",
    "model answers after every chapter. Accuracy",
    "falls as the evidence grows further apart,",
    "most of all for the smaller models we tried.",
]
_TABLE = [
    ["Model", "Accuracy", "Tokens", "Cost"],
    ["Alpha", "0.71", "12000", "0.40"],
    ["Beta", "0.64", "9000", "0.25"],
    ["Gamma", "0.58", "30000", "1.10"],
]
_SCAN = [
    "Scanned papers hold pictures of their pages.",
    "Text recognition reads the words back from",
    "the picture, so a quote can still be found",
    "on the page it cites, even in an old paper.",
]


@dataclass(frozen=True)
class Fixture:
    """One difficult PDF: its file name, what makes it hard, its truth in reading order (one
    entry per line, or per table cell), and the PDF itself."""

    name: str
    kind: str
    truth: list[str]
    make: Callable[[], bytes]


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def text_pdf(lines: list[tuple[float, float, str]]) -> bytes:
    """A one-page Letter PDF with a text layer: each ``(x, y, text)`` set in 10 pt Helvetica at
    ``(x, y)`` points from the bottom-left corner."""
    stream = " ".join(
        f"BT /F1 10 Tf {x:g} {y:g} Td ({_escape(text)}) Tj ET" for x, y, text in lines
    ).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


FIXTURE_DATE = time.gmtime(0)
"""The creation and modification date written into the scan fixture, so its bytes never change."""


def scanned_pdf(lines: list[str], resolution: int = 150) -> bytes:
    """A one-page Letter PDF that is only a picture of ``lines``, black and white and turned by
    0.6 degrees as a scanner leaves it, with no text layer."""
    from PIL import Image, ImageDraw, ImageFont  # pdfplumber's dependency, as OCR draws pages

    size = (int(8.5 * resolution), int(11 * resolution))
    image = Image.new("L", size, 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=resolution // 5)
    for n, line in enumerate(lines):
        draw.text((resolution, resolution + n * resolution // 3), line, fill=0, font=font)
    image = image.rotate(0.6, fillcolor=255).convert("1")
    buffer = io.BytesIO()
    # fixed dates: Pillow writes the time of the build otherwise, so the bytes changed (#685)
    image.save(
        buffer,
        format="PDF",
        resolution=float(resolution),
        creationDate=FIXTURE_DATE,
        modDate=FIXTURE_DATE,
    )
    return buffer.getvalue()


def _two_columns() -> bytes:
    title = [(72.0, 720.0, "Reading Long Stories")]
    left = [(72.0, 690.0 - 14 * n, line) for n, line in enumerate(_LEFT)]
    right = [(320.0, 690.0 - 14 * n, line) for n, line in enumerate(_RIGHT)]
    return text_pdf(title + left + right)


def _table() -> bytes:
    lines = [(72.0, 720.0, "Table 1. Results on the benchmark.")]
    for r, row in enumerate(_TABLE):
        lines += [(72.0 + 120 * c, 690.0 - 16 * r, cell) for c, cell in enumerate(row)]
    return text_pdf(lines)


FIXTURES = (
    Fixture("scan.pdf", "scan", _SCAN, lambda: scanned_pdf(_SCAN)),
    Fixture(
        "two-column.pdf", "two_column", ["Reading Long Stories", *_LEFT, *_RIGHT], _two_columns
    ),
    Fixture(
        "table.pdf",
        "table",
        ["Table 1. Results on the benchmark.", *(cell for row in _TABLE for cell in row)],
        _table,
    ),
)
"""The fixed set; each PDF is well under 200 KB."""


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


def similarity(text: str, truth: str) -> float:
    """How alike two texts are, from 0 to 1: :class:`difflib.SequenceMatcher`'s ratio over the
    characters, case and runs of white space aside (1.0 for the same text)."""
    a, b = _norm(text), _norm(truth)
    if not a and not b:
        return 1.0
    return round(SequenceMatcher(None, a, b, autojunk=False).ratio(), 4)


def in_order(text: str, parts: list[str]) -> bool:
    """Whether every one of ``parts`` is in ``text`` (case and white space aside), each after the
    one before it: the reading order of the truth's lines, or a table's cells row by row."""
    found, at = _norm(text), 0
    for part in parts:
        match = re.search(r"(?<!\w)" + re.escape(_norm(part)) + r"(?!\w)", found[at:])
        if match is None:
            return False
        at += match.end()
    return True


class PdfScore(BaseModel):
    """What the eval measured for one fixture; ``skipped`` says why it was not read."""

    model_config = ConfigDict(frozen=True)

    name: str
    kind: str
    size_bytes: int
    similarity: float | None = None
    order_kept: bool | None = None
    ocr_pages: list[int] = []
    passed: bool | None = None
    skipped: str | None = None
    error: str | None = None
    """Why the pipeline read no text from it (it then scores 0)."""
    text: str = ""
    """The text the pipeline read, to compare with the truth by eye."""


class PdfEvalResult(BaseModel):
    """The difficult-PDF eval's result; written as ``eval/results/<date>-pdfs.json``."""

    model_config = ConfigDict(frozen=True)

    min_similarity: float
    files: list[PdfScore]
    passed: bool
    """Every file that was read passed (a skipped file neither passes nor fails)."""
    total_cost_usd: float = 0.0


def run_pdf_eval(
    reader: ocr.PageReader | None = None, *, min_similarity: float = MIN_SIMILARITY
) -> PdfEvalResult:
    """Read every fixture through the ingest pipeline, OCR by ``reader``, and score it (see the
    module doc). Without a reader the scan is skipped, with the reason."""
    scores = []
    for fixture in FIXTURES:
        data = fixture.make()
        if fixture.kind == "scan" and reader is None:
            why = f"{ocr.PROGRAM} is not installed, so a scan cannot be read"
            scores.append(
                PdfScore(name=fixture.name, kind=fixture.kind, size_bytes=len(data), skipped=why)
            )
            continue
        try:
            extraction = extract_pages(data, reader)
        except (PdfReadError, NoTextError) as exc:  # a fixture with no text scores 0
            text, pages = "", []
            problem: str | None = f"{type(exc).__name__}: {exc}"
        else:
            text = "\n".join(p.text for p in extraction.pages)
            pages, problem = extraction.ocr_pages, None
        score = similarity(text, "\n".join(fixture.truth))
        kept = in_order(text, fixture.truth)
        scores.append(
            PdfScore(
                name=fixture.name,
                kind=fixture.kind,
                size_bytes=len(data),
                similarity=score,
                order_kept=kept,
                ocr_pages=pages,
                passed=score >= min_similarity and kept,
                error=problem,
                text=text,
            )
        )
    read = [s for s in scores if s.skipped is None]
    return PdfEvalResult(
        min_similarity=min_similarity, files=scores, passed=all(s.passed for s in read)
    )
