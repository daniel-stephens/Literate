"""A minimal PDF writer for tests: Helvetica text as one block or placed lines, no dependency.

Real papers are never read in unit tests (AGENTS §3); these PDFs are just valid enough for
pdfplumber to extract the text back, page by page.
"""

from __future__ import annotations


def _escape(line: str) -> str:
    return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


Placed = tuple[float, float, str]
"""A line at ``(x, y)`` in points from the bottom-left corner. Words separated by ``|`` are set
with a kerning gap of :data:`KERN_GAP` instead of a space, as many papers set them."""
KERN_GAP = 250
"""The ``TJ`` offset between ``|``-separated words: 2.75 pt at 11 pt, inside pdfplumber's default
``x_tolerance`` of 3 (so the default reading runs the words together) and outside 1.5."""


def make_pdf(pages: list[list[str]]) -> bytes:
    """A PDF with one page per entry; each entry is the page's lines, top to bottom.

    An empty list gives a page with no text.
    """
    return _pdf([_stream(lines) for lines in pages])


Turned = tuple[float, float, str, bool]
"""A line turned 90 degrees at ``(x, y)``: counter-clockwise when the flag is set (reading upwards,
as arXiv's side stamp does), else clockwise (reading downwards). ``|`` kerns words apart."""


def make_placed_pdf(
    pages: list[list[Placed]],
    width: int = 612,
    left: int = 0,
    turned: list[list[Turned]] | None = None,
) -> bytes:
    """A PDF whose lines are placed at given positions (for columns), ``width`` points wide, its
    MediaBox starting at x = ``left`` (positions are in the same coordinates); ``turned`` adds
    rotated lines to each page."""
    extra = turned or [[] for _ in pages]
    streams = [
        b" ".join(part for part in (_placed_stream(lines), _turned_stream(rot)) if part)
        for lines, rot in zip(pages, extra, strict=True)
    ]
    return _pdf(streams, width, left)


Sized = tuple[float, float, float, str]
"""A line at ``(x, y)`` set in type of the given size: ``(x, y, size, text)``. ``|`` joins two
runs with no gap, and a run starting with ``^`` is set at 80% of the size (small caps)."""


def make_sized_pdf(pages: list[list[Sized]]) -> bytes:
    """A PDF whose lines are placed and sized one by one (for titles in large type)."""
    streams = []
    for lines in pages:
        ops = []
        for x, y, size, text in lines:
            runs = "".join(
                f"/F1 {size * 0.8:g} Tf ({_escape(run[1:])}) Tj "
                if run.startswith("^")
                else f"/F1 {size:g} Tf ({_escape(run)}) Tj "
                for run in text.split("|")
            )
            ops.append(f"BT {x} {y} Td {runs}ET")
        streams.append(" ".join(ops).encode("latin-1"))
    return _pdf(streams)


def _turned_stream(lines: list[Turned]) -> bytes:
    ops = []
    for x, y, text, counter_clockwise in lines:
        matrix = "0 1 -1 0" if counter_clockwise else "0 -1 1 0"
        words = " ".join(f"({_escape(w)})" for w in text.split("|"))
        kerned = words.replace(") (", f") -{KERN_GAP} (")
        ops.append(f"BT /F1 10 Tf {matrix} {x} {y} Tm [{kerned}] TJ ET")
    return " ".join(ops).encode("latin-1")


def _stream(lines: list[str]) -> bytes:
    ops = "".join(f"({_escape(line)}) Tj 0 -16 Td " for line in lines)
    return f"BT /F1 11 Tf 72 740 Td {ops}ET".encode("latin-1") if lines else b""


def _placed_stream(lines: list[Placed]) -> bytes:
    ops = []
    for x, y, text in lines:
        words = " ".join(f"({_escape(w)})" for w in text.split("|"))
        kerned = words.replace(") (", f") -{KERN_GAP} (")
        ops.append(f"BT /F1 11 Tf {x} {y} Td [{kerned}] TJ ET")
    return " ".join(ops).encode("latin-1")


def _pdf(streams: list[bytes], width: int = 612, left: int = 0) -> bytes:
    count = len(streams)
    font_id = 3 + 2 * count
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            "<< /Type /Pages /Kids ["
            + " ".join(f"{3 + 2 * i} 0 R" for i in range(count))
            + f"] /Count {count} >>"
        ).encode(),
    ]
    for i, stream in enumerate(streams):
        page_id, content_id = 3 + 2 * i, 4 + 2 * i
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [{left} 0 {left + width} 792] "
                f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"
            ).encode()
        )
        assert page_id == len(objects)
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def make_scanned_pdf(pages: list[list[str]], resolution: int = 150) -> bytes:
    """A PDF whose pages are pictures of the given lines, as a scanner makes them: each page of
    :func:`make_pdf` is drawn and saved as one image over the page, with no text."""
    import io

    import pdfplumber

    with pdfplumber.open(io.BytesIO(make_pdf(pages))) as pdf:
        images = [page.to_image(resolution=resolution).original.convert("L") for page in pdf.pages]
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], resolution=resolution)
    return out.getvalue()


def join_pdfs(*parts: bytes) -> bytes:
    """The pages of several PDFs as one PDF, in order (a paper with some pages scanned)."""
    import io

    import pypdfium2

    joined = pypdfium2.PdfDocument.new()
    for part in parts:
        source = pypdfium2.PdfDocument(part)
        joined.import_pages(source)
    out = io.BytesIO()
    joined.save(out)
    return out.getvalue()
