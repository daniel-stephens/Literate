"""Page-numbered text from a PDF (SPEC §3.7), with pdfplumber.

Ported from the prototype's ``documents/services/ingestion_service.py``
(``_extract_text_from_pdf``): the same pdfplumber calls and error classes, but the text is kept per
page (``[PageText(page=1, text=…), …]``) so every quote can cite its page (SPEC §2 rule 2), pages
with no text keep their number, and a page that fails is reported instead of silently skipped.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import pdfplumber

from literate.core.models import PageText

PDF_MAGIC = b"%PDF-"
MAGIC_WINDOW = 1024
"""The ``%PDF-`` header may follow a little junk; readers look this far."""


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
                    text = page.extract_text() or ""
                except Exception as exc:  # one bad page must not lose the paper; it is reported
                    warnings.append(f"page {number}: {type(exc).__name__}: {exc}")
                    text = ""
                pages.append(PageText(page=number, text=text))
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
