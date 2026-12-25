"""Ingest one uploaded file into the library: paper record, page map, events (SPEC §3.7, §3.1).

:func:`ingest_file` reads ``files/<name>`` through the store, extracts the page map, reads basic
metadata and writes ``text/<id>.pages.json`` and ``papers/<id>.json``. The paper id comes from the
file's SHA-256, so the same bytes uploaded twice are one paper. Every outcome is an event:
``ingest.done``, ``ingest.duplicate`` or ``ingest.failed`` with the reason; a failure writes no
paper. Ported in part from the prototype's ``documents/services/ingestion_service.py``.

A PDF of a paper imported from a database export (H8-2) attaches to that record instead of becoming
a new paper (:meth:`Library.match`): the record gains the file and its page text, and an
``ingest.attached`` event (not ``ingest.done``: PRISMA does not count it as a new record) names the
``import_run_id`` and the ``upload_id`` the bytes would have had.
"""

from __future__ import annotations

import hashlib
from pathlib import PurePath

from pydantic import BaseModel, ConfigDict

from literate.core.dedupe import normalise_doi, titles_match
from literate.core.models import Event, PaperRecord
from literate.core.store_api import Store
from literate.ingest import ocr
from literate.ingest.metadata import extract_metadata
from literate.ingest.pdf import NoTextError, PdfReadError, extract_pages
from literate.ingest.quality import text_problems

INGEST_ACTOR = "literate-ingest"
INGEST_DONE = "ingest.done"
INGEST_DUPLICATE = "ingest.duplicate"
INGEST_FAILED = "ingest.failed"
INGEST_ATTACHED = "ingest.attached"
"""An upload that became the full text of an imported record (H8-2)."""
ID_PREFIX = "p-"
ID_HEX = 12
IMPORTED = "import:"
"""Prefix of an imported record's ``found_via`` (``literate.ingest.imports``)."""
UPLOAD_ID = "upload"
"""Key in an imported record's ``external_ids`` of the id its attached PDF's bytes have."""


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


def ingest_file(
    store: Store, name: str, *, by: str = INGEST_ACTOR, library: Library | None = None
) -> IngestResult:
    """Turn the upload ``files/<name>`` into a paper with page-numbered text.

    ``library`` is the index of the project's papers a batch of uploads shares, so the papers are
    read once for the batch and not once per PDF (#397); without one it is built here.

    Raises:
        IngestError: the file is not a readable PDF or has no text (recorded as ``ingest.failed``).
        UnknownRecordError: there is no such upload.
    """
    data = store.read_file(name)
    paper_id = paper_id_for(data)
    library = library or Library(store)
    holder = paper_id if store.has_paper(paper_id) else library.holder(paper_id)
    if holder is not None:
        existing = store.read_paper(holder)
        _event(store, INGEST_DUPLICATE, by, {"file": name, "paper_id": holder})
        return IngestResult(paper=existing, duplicate=True)
    try:
        extraction = extract_pages(data, ocr.reader())
    except (PdfReadError, NoTextError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        _event(store, INGEST_FAILED, by, {"file": name, "paper_id": paper_id, "error": reason})
        raise IngestError(f"{name}: {reason}") from exc
    pages_written = False
    try:  # everything after extraction is recorded too; the paper record is written last
        meta = extract_metadata(extraction.pages, extraction.title)
        # the pages that failed; a title the layout could not give ("title: …") lost no text
        failed = [w for w in extraction.warnings if w.startswith("page ")]
        problems = text_problems(extraction.pages, failed)
        imported = library.fresh_match(meta.doi, meta.title, meta.year)
        if imported is not None:
            paper = imported.model_copy(
                update={
                    "doi": imported.doi or meta.doi,
                    "year": imported.year or meta.year,
                    "abstract": imported.abstract or meta.abstract,
                    "external_ids": {**imported.external_ids, UPLOAD_ID: paper_id},
                    "file": name,
                    "text_path": f"text/{imported.id}.pages.json",
                    "page_count": len(extraction.pages),
                    "text_problems": problems,
                    "ocr_pages": extraction.ocr_pages,
                }
            )
        else:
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
                text_problems=problems,
                ocr_pages=extraction.ocr_pages,
            )
        store.write_pages(paper.id, extraction.pages)
        pages_written = True
        store.write_paper(paper)
        library.wrote(paper)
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
        INGEST_DONE if imported is None else INGEST_ATTACHED,
        by,
        {
            "file": name,
            "paper_id": paper.id,
            **(
                {
                    "import_run_id": paper.found_via.removeprefix(IMPORTED),
                    "upload_id": paper_id,
                }
                if imported is not None
                else {}
            ),
            "pages": len(extraction.pages),
            "chars": sum(len(p.text) for p in extraction.pages),
            "title_found": meta.title is not None,
            "warnings": extraction.warnings,
            "text_problems": problems,
            "ocr_pages": extraction.ocr_pages,
        },
    )
    return IngestResult(paper=paper, warnings=tuple(extraction.warnings))


class Library:
    """What ingesting a PDF needs to know of the project's papers, read once: the imported records
    still without a PDF, and which paper holds which uploaded PDF. One is shared by a batch of
    uploads (``JobEnv.shared``) and kept current with :meth:`wrote`, so a batch over a large
    imported library reads the papers once, not once per PDF (#397). It is used from one thread
    (a job runner's), and it knows nothing of papers another request writes meanwhile."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._waiting: dict[str, PaperRecord] = {}
        self._holders: dict[str, str] = {}
        self._loaded = False

    def _load(self) -> None:
        """Read the papers, at the first question asked: inside the first job of a batch, so a
        record that cannot be read fails that job and is recorded like any other failure."""
        if self._loaded:
            return
        # into fresh tables, kept only when every paper was read: after a failure the index is
        # still unloaded, so the next job reads again and fails with its own recorded error
        # (a partial index would let it miss a match and report success)
        waiting: dict[str, PaperRecord] = {}
        holders: dict[str, str] = {}
        for paper_id in self._store.list_papers():
            _index(self._store.read_paper(paper_id), waiting, holders)
        self._waiting, self._holders, self._loaded = waiting, holders, True

    def wrote(self, paper: PaperRecord) -> None:
        """Take in ``paper`` as it was just written (or read)."""
        self._load()
        _index(paper, self._waiting, self._holders)

    def holder(self, upload_id: str) -> str | None:
        """The imported paper that already holds the PDF whose bytes have the id ``upload_id``."""
        self._load()
        return self._holders.get(upload_id)

    def fresh_match(
        self, doi: str | None, title: str | None, year: int | None
    ) -> PaperRecord | None:
        """:meth:`match`, with the matched record read again from the store: the index only finds
        it. What is written back is then built on the record as it is now, so a change made to it
        since the index was read (by another command on the project) is kept. A record that has
        gained a PDF meanwhile is no match any more, and the next candidate is tried."""
        while (found := self.match(doi, title, year)) is not None:
            current = self._store.read_paper(found.id)
            self.wrote(current)
            if current.text_path is None:
                return current
        return None

    def match(self, doi: str | None, title: str | None, year: int | None) -> PaperRecord | None:
        """The imported record without a PDF that a PDF with this metadata is the full text of.

        Its DOI first; else the one record whose normalised title matches
        (:func:`~literate.core.dedupe.titles_match`) and whose year agrees (or either is
        unknown). Two records matching by title are ambiguous: none is chosen, and the PDF
        becomes a new paper."""
        self._load()
        candidates = list(self._waiting.values())
        wanted = normalise_doi(doi)
        if wanted:
            for paper in candidates:
                if normalise_doi(paper.doi) == wanted:
                    return paper
        if not title:
            return None
        by_title = [
            paper
            for paper in candidates
            if titles_match(paper.title, title)
            and (year is None or paper.year is None or paper.year == year)
            # a PDF with its own DOI (a preprint, a corrigendum) is not another DOI's record
            and not (wanted and normalise_doi(paper.doi) and normalise_doi(paper.doi) != wanted)
        ]
        return by_title[0] if len(by_title) == 1 else None


def _index(paper: PaperRecord, waiting: dict[str, PaperRecord], holders: dict[str, str]) -> None:
    """Put ``paper`` into a :class:`Library`'s two tables."""
    upload_id = paper.external_ids.get(UPLOAD_ID)
    if upload_id:
        holders[upload_id] = paper.id
    if paper.found_via.startswith(IMPORTED) and paper.text_path is None:
        waiting[paper.id] = paper
    else:
        waiting.pop(paper.id, None)


def _event(store: Store, kind: str, by: str, data: dict[str, object]) -> None:
    store.append("events", Event(kind=kind, stage="gather.upload", by=by, data=data))
