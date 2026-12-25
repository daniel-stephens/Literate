"""The person's own documents for scoping: a proposal, notes, a draft protocol, a question list.

An attachment is kept apart from the paper library, in the project's ``attachments/`` folder: the
original under ``attachments/files/`` and its extracted text under ``attachments/text/``. It never
becomes a paper. The scoping agent, the chat agent and the explore agent read the text
(:func:`attachments_text`); only a person adds or removes one, and each change is an event.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict

from literate.core.machine import require_human
from literate.core.models import Event
from literate.core.nul import contains_nul, strip_nul
from literate.core.paths import validate_filename
from literate.core.store_api import Store
from literate.ingest.pdf import NoTextError, PdfReadError, extract_pages

ATTACHMENT_TYPES = (".pdf", ".docx", ".txt", ".md")
"""File types an attachment may have."""
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
"""Largest attachment accepted."""
MAX_SHOWN_CHARS = 40_000
"""Most characters of attachment text put in an agent's message, in total."""
ADDED = "attachment.added"
REMOVED = "attachment.removed"
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class AttachmentError(ValueError):
    """An attachment that cannot be used: wrong type, empty, too large, or without text."""


class Attachment(BaseModel):
    """One attachment as listed: its name and the size of its text."""

    model_config = ConfigDict(frozen=True)

    name: str
    chars: int


def extract_text(name: str, data: bytes) -> str:
    """The text of an attachment named ``name``, by its extension.

    Raises:
        AttachmentError: an unsupported type, an empty or unreadable file, or no text in it.
    """
    kind = _kind(name)
    if not data:
        raise AttachmentError(f"{name} is empty")
    if kind == ".pdf":
        try:
            pages = extract_pages(data).pages
        except NoTextError as exc:
            raise AttachmentError(
                f"{name} has no text to read (a scanned PDF needs text recognition first)"
            ) from exc
        except PdfReadError as exc:
            raise AttachmentError(f"{name} cannot be read: {exc}") from exc
        text = "\n\n".join(f"[page {p.page}]\n{p.text.strip()}" for p in pages if p.text.strip())
    elif kind == ".docx":
        text = _docx_text(name, data)
    else:
        text = data.decode("utf-8", errors="replace").removeprefix("﻿")
    text = strip_nul(text)  # no meaning in a document, and a database cannot store it
    if not text.strip():
        raise AttachmentError(f"{name} has no text to read")
    return text.strip()


def _kind(name: str) -> str:
    lowered = name.lower()
    for kind in ATTACHMENT_TYPES:
        if lowered.endswith(kind):
            return kind
    raise AttachmentError(
        f"{name} is not a type that can be attached; use {', '.join(ATTACHMENT_TYPES)}"
    )


def _docx_text(name: str, data: bytes) -> str:
    """The paragraphs of a Word document, from ``word/document.xml`` (tabs and breaks kept)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise AttachmentError(f"{name} cannot be read as a Word document") from exc
    paragraphs = []
    for paragraph in root.iter(f"{_WORD}p"):
        pieces = []
        for node in paragraph.iter():
            if node.tag == f"{_WORD}t":
                pieces.append(node.text or "")
            elif node.tag == f"{_WORD}tab":
                pieces.append("\t")
            elif node.tag in (f"{_WORD}br", f"{_WORD}cr"):
                pieces.append("\n")
        paragraphs.append("".join(pieces))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(paragraphs))


def add_attachment(store: Store, name: str, data: bytes, by: str) -> Attachment:
    """Extract the text of ``data`` and keep it as the attachment ``name``; records
    ``attachment.added``. One of the same name is replaced, and kept as withdrawn (the event's
    ``replaced`` says under which name).

    Raises:
        ApprovalError: ``by`` is not a person's id.
        AttachmentError: too large, or see :func:`extract_text`. Nothing is written.
        InvalidNameError: ``name`` is not a valid file name.
    """
    require_human(by, "attach a document")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise AttachmentError(f"{name} is larger than {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB")
    text = extract_text(name, data)
    name = validate_filename(name)
    if contains_nul(text):  # checked before the earlier one is withdrawn: a refusal keeps it
        raise AttachmentError(f"{name}: its text contains a NUL character")
    record: dict[str, object] = {"name": name, "chars": len(text)}
    if name in store.list_attachments():  # replaced in one step: a failure keeps the earlier one
        record["replaced"] = store.replace_attachment(name, data, text)
    else:
        store.add_attachment(name, data, text)
    store.append("events", Event(kind=ADDED, by=by, data=record))
    return Attachment(name=name, chars=len(text))


def remove_attachment(store: Store, name: str, by: str) -> str:
    """Remove the attachment ``name`` from what the agents see (kept as withdrawn, never
    deleted); records ``attachment.removed`` with the name it is kept under.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        UnknownRecordError: no such attachment.

    Returns:
        The attachment's normalised name.
    """
    require_human(by, "remove an attachment")
    name = validate_filename(name)
    kept = store.withdraw_attachment(name)
    store.append("events", Event(kind=REMOVED, by=by, data={"name": name, "kept_as": kept}))
    return name


def list_attachments(store: Store) -> list[Attachment]:
    """Every attachment, by name, with the size of its text."""
    return [
        Attachment(name=name, chars=len(store.read_attachment_text(name)))
        for name in store.list_attachments()
    ]


def attachments_text(store: Store, limit: int = MAX_SHOWN_CHARS) -> str | None:
    """The attachments' text for an agent's message, cut past ``limit`` characters in total
    (saying so); ``None`` when there is none."""
    names = store.list_attachments()
    if not names:
        return None
    left = limit
    parts: list[str] = []
    for name in names:
        text = store.read_attachment_text(name)
        if left <= 0:
            parts.append(
                f"## {name}\n[not shown: the documents are longer than this message allows]"
            )
            continue
        shown = text[:left]
        left -= len(shown)
        cut = (
            "\n[… cut: the documents are longer than this message allows]" if shown != text else ""
        )
        parts.append(f"## {name}\n{shown}{cut}")
    return "\n\n".join(parts)
