"""Ingest one uploaded file into the library: paper record, page map, events (SPEC §3.7, §3.1).

:func:`ingest_file` reads ``files/<name>`` through the store, extracts the page map, reads basic
metadata and writes ``text/<id>.pages.json`` and ``papers/<id>.json``. The paper id comes from the
file's SHA-256, so the same bytes uploaded twice are one paper. Every outcome is an event:
``ingest.done``, ``ingest.duplicate`` or ``ingest.failed`` with the reason; a failure writes no
paper. Ported in part from the prototype's ``documents/services/ingestion_service.py``.
"""

from __future__ import annotations

import hashlib
from pathlib import PurePath

from pydantic import BaseModel, ConfigDict

from literate.core.models import Event, PaperRecord
from literate.core.store import ProjectStore
from literate.ingest.metadata import extract_metadata
from literate.ingest.pdf import NoTextError, PdfReadError, extract_pages

INGEST_ACTOR = "literate-ingest"
INGEST_DONE = "ingest.done"
INGEST_DUPLICATE = "ingest.duplicate"
INGEST_FAILED = "ingest.failed"
ID_PREFIX = "p-"
ID_HEX = 12


class IngestError(Exception):
    """The file could not be ingested; an ``ingest.failed`` event already records why."""


class IngestResult(BaseModel):
    """The paper a file became, and whether it was already in the library."""

    model_config = ConfigDict(frozen=True)

    paper: PaperRecord
    duplicate: bool = False
    warnings: tuple[str, ...] = ()


def paper_id_for(data: bytes) -> str:
    """The library id for a file's bytes: ``p-`` and the first 12 hex digits of its SHA-256."""
    return ID_PREFIX + hashlib.sha256(data).hexdigest()[:ID_HEX]


def ingest_file(store: ProjectStore, name: str, *, by: str = INGEST_ACTOR) -> IngestResult:
    """Turn the upload ``files/<name>`` into a paper with page-numbered text.

    Raises:
        IngestError: the file is not a readable PDF or has no text (recorded as ``ingest.failed``).
        UnknownRecordError: there is no such upload.
    """
    data = store.read_file(name)
    paper_id = paper_id_for(data)
    if store.has_paper(paper_id):
        existing = store.read_paper(paper_id)
        _event(store, INGEST_DUPLICATE, by, {"file": name, "paper_id": paper_id})
        return IngestResult(paper=existing, duplicate=True)
    try:
        extraction = extract_pages(data)
    except (PdfReadError, NoTextError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        _event(store, INGEST_FAILED, by, {"file": name, "paper_id": paper_id, "error": reason})
        raise IngestError(f"{name}: {reason}") from exc
    pages_written = False
    try:  # everything after extraction is recorded too; the paper record is written last
        meta = extract_metadata(extraction.pages)
        paper = PaperRecord(
            id=paper_id,
            title=meta.title or PurePath(name).stem,
            year=meta.year,
            doi=meta.doi,
            abstract=meta.abstract,
            external_ids={"arxiv": meta.arxiv_id} if meta.arxiv_id else {},
            source="upload",
            found_via="upload",
            file=name,
            text_path=f"text/{paper_id}.pages.json",
            page_count=len(extraction.pages),
        )
        store.write_pages(paper_id, extraction.pages)
        pages_written = True
        store.write_paper(paper)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        # a page map left without a paper is harmless (no paper points at it, and ingesting the
        # same bytes again rewrites it), but the event says so
        _event(
            store,
            INGEST_FAILED,
            by,
            {"file": name, "paper_id": paper_id, "error": reason, "pages_written": pages_written},
        )
        raise IngestError(f"{name}: {reason}") from exc
    _event(
        store,
        INGEST_DONE,
        by,
        {
            "file": name,
            "paper_id": paper_id,
            "pages": len(extraction.pages),
            "chars": sum(len(p.text) for p in extraction.pages),
            "title_found": meta.title is not None,
            "warnings": extraction.warnings,
        },
    )
    return IngestResult(paper=paper, warnings=tuple(extraction.warnings))


def _event(store: ProjectStore, kind: str, by: str, data: dict[str, object]) -> None:
    store.append("events", Event(kind=kind, stage="gather.upload", by=by, data=data))
