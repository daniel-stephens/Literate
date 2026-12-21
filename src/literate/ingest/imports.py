"""Import a database export as a reproducible search record (backlog H8-2).

Gathering is upload-only (DECISIONS 2026-11-24): a person runs a search in a database themselves
and imports what it exported. PRISMA 2020 items 6-7 and PRISMA-S (Rethlefsen et al., Syst Rev
2021;10:39) ask for each source's name, the platform it was searched on, the full query, its limits
and filters and the date of the search. :func:`import_export` refuses an import without the source,
the query or the date, so the record is always complete enough to repeat.

One import is one :class:`~literate.core.models.SearchRun` with ``kind="import"``: the file's name
and SHA-256 (proof of which file was read), the records exactly as the file held them, and the
person's account of the search. The records are then merged into the library through
:func:`~literate.core.dedupe.dedupe` and one ``papers.merged`` event carrying ``import_run_id``
records what was identified, the duplicates (within the file and against the library) and what
was added, so PRISMA's counts come from the log (SPEC §2 rule 3). Imports are allowed only at
``gather.upload``, where they drive the checkpoint as an upload does. Everything is checked before
anything is written: a refused import writes nothing.
"""

from __future__ import annotations

import hashlib
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.dedupe import dedupe
from literate.core.flow import MAX_MERGES_LOGGED, PAPERS_FAILED, PAPERS_MERGED, ProjectFlow
from literate.core.machine import TransitionError, require_human
from literate.core.models import Event, PaperRecord, SearchRun
from literate.core.store import CorruptProjectError, UnknownRecordError
from literate.core.store_api import Store
from literate.ingest.exports import ExportError, ExportFormat, ExportRecord, parse_export
from literate.ingest.ingest import ID_HEX, ID_PREFIX
from literate.ingest.upload import CHECKPOINT, check_uploads, library_summary

IMPORT_PREFIX = "import-"
"""Import run ids are ``import-`` and the first 12 hex digits of the file's SHA-256."""
FOUND_VIA_PREFIX = "import:"
"""An imported paper's ``found_via`` is ``import:<run_id>``."""
SourceType = Literal["database", "register", "website", "other"]
"""What kind of source was searched (PRISMA 2020 item 6; contract C8)."""


class ImportRefusedError(ValueError):
    """An import cannot be made; raised before anything is written."""


class SearchDetails(BaseModel):
    """The person's account of the search they ran (PRISMA-S items 1-3, 8, 9 and 13)."""

    model_config = ConfigDict(frozen=True)

    source: str
    """The database, register or website searched, e.g. ``Scopus``."""
    query: str
    """The search exactly as it was run."""
    searched_on: date
    platform: str | None = None
    """The interface, when it differs from the source, e.g. ``Ovid`` for MEDLINE."""
    limits: str | None = None
    filters: str | None = None
    source_type: SourceType = "database"


class ImportReport(BaseModel):
    """What one import did."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    file: str
    records_in_file: int
    added: int
    duplicates: int
    """Records merged into another: within the file and against the library."""
    within_file_duplicates: int
    enriched: int
    """Library papers that gained fields from an imported duplicate."""
    library_size: int
    submitted: bool
    """Whether ``gather.upload`` was submitted for review by this import."""


def check_details(details: SearchDetails) -> SearchDetails:
    """``details`` with blank optional fields as ``None``; refuses a missing source, query or date.

    Raises:
        ImportRefusedError: the source or query is blank, or the date is in the future.
    """
    if not details.source.strip():
        raise ImportRefusedError("name the source you searched (e.g. Scopus)")
    if not details.query.strip():
        raise ImportRefusedError("give the query exactly as you ran it")
    if details.searched_on > date.today():
        raise ImportRefusedError(f"the search date {details.searched_on} is in the future")

    def blank(value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    return details.model_copy(
        update={
            "source": details.source.strip(),
            "query": details.query.strip(),
            "platform": blank(details.platform),
            "limits": blank(details.limits),
            "filters": blank(details.filters),
        }
    )


def imported_runs(store: Store) -> tuple[list[SearchRun], list[tuple[str, str]]]:
    """The import runs whose records were merged into the library, in import order, and
    ``(run_id, reason)`` for each merged import whose run cannot be read."""
    runs: list[SearchRun] = []
    missing: list[tuple[str, str]] = []
    for event in store.read("events"):
        run_id = event.data.get("import_run_id")
        if event.kind == PAPERS_MERGED and isinstance(run_id, str):
            try:
                runs.append(store.read_search_run(run_id))
            except (UnknownRecordError, CorruptProjectError) as exc:
                missing.append((run_id, str(exc)))
    return runs, missing


def import_export(
    flow: ProjectFlow,
    name: str,
    data: bytes,
    details: SearchDetails,
    by: str,
    fmt: ExportFormat | None = None,
) -> ImportReport:
    """Store the export ``name`` as an import run and merge its records into the library.

    Raises:
        ApprovalError: ``by`` is not a person's id.
        TransitionError: the project is not at ``gather.upload``.
        ImportRefusedError: missing details, an unreadable or empty file, or a file already
            imported.
        UploadError: an unsafe file name, or the name is taken by a different file.
        Nothing is written in any of these cases.
    """
    require_human(by, "import a search")
    machine = flow.machine
    if machine.current_checkpoint != CHECKPOINT:
        raise TransitionError(
            f"a search export is imported at {CHECKPOINT}; the project is at "
            f"{machine.current_checkpoint!r}"
        )
    details = check_details(details)
    [(name, data)] = check_uploads(flow, [(name, data)])
    try:
        parsed = parse_export(name, data, fmt)
    except ExportError as exc:
        raise ImportRefusedError(str(exc)) from exc
    sha = hashlib.sha256(data).hexdigest()
    run_id = IMPORT_PREFIX + sha[:ID_HEX]
    store = flow.store
    if any(
        e.kind == PAPERS_MERGED and e.data.get("import_run_id") == run_id
        for e in store.read("events")
    ):
        raise ImportRefusedError(f"{name} was already imported (run {run_id})")
    records = [_paper(sha, run_id, details.source, i, r) for i, r in enumerate(parsed)]

    if machine.status == "awaiting_review":
        machine.reopen(CHECKPOINT, f"Importing {name}", by=by)
    if machine.status != "drafting":
        flow.start_drafting(CHECKPOINT, by=by)
    store.add_file(name, data)
    # a retry after a failed merge replaces its run; a merged run is refused above
    store.write_search_run(
        SearchRun(
            run_id=run_id,
            database=details.source,
            query=details.query,
            protocol_version=store.meta.protocol_version,
            hits=len(records),
            raw_ids=[r.id for r in records],
            kind="import",
            by=by,
            records=records,
            file=name,
            file_sha256=sha,
            searched_on=details.searched_on,
            platform=details.platform,
            limits=details.limits,
            filters=details.filters,
            source_type=details.source_type,
            records_in_file=len(records),
        )
    )
    report = _merge(flow, run_id, name, records, by)
    library = len(store.list_papers())
    flow.submit(
        CHECKPOINT,
        summary=(
            f"{library_summary(library)}: imported {len(records)} records from {details.source} "
            f"({report.added} added, {report.duplicates} duplicates)"
        ),
        by=by,
    )
    return report.model_copy(update={"library_size": library, "submitted": True})


def _paper(sha: str, run_id: str, source: str, index: int, record: ExportRecord) -> PaperRecord:
    """The library record for the ``index``-th record of the file with SHA-256 ``sha``."""
    digest = hashlib.sha256(f"{sha}:{index}".encode()).hexdigest()
    return PaperRecord(
        id=ID_PREFIX + digest[:ID_HEX],
        title=record.title,
        authors=list(record.authors),
        year=record.year,
        doi=record.doi,
        abstract=record.abstract,
        venue=record.venue,
        external_ids=dict(record.external_ids),
        source=source,
        found_via=FOUND_VIA_PREFIX + run_id,
    )


def _merge(
    flow: ProjectFlow, run_id: str, name: str, records: list[PaperRecord], by: str
) -> ImportReport:
    """Merge ``records`` into the library; one ``papers.merged`` (or ``papers.failed``) event."""
    store = flow.store
    written: list[str] = []
    try:
        # papers an earlier failed attempt wrote are added again, not counted as duplicates
        earlier = {
            str(paper_id)
            for e in store.read("events")
            if e.kind == PAPERS_FAILED and e.data.get("import_run_id") == run_id
            for paper_id in e.data.get("written", [])
        }
        library = [store.read_paper(i) for i in store.list_papers() if i not in earlier]
        known = {p.id for p in library}
        result = dedupe(library, records)
        for paper in result.enriched:
            store.write_paper(paper)
        for paper in result.added:
            store.write_paper(paper)
            written.append(paper.id)
    except Exception as exc:  # recorded, never silent; the import can be run again
        store.append(
            "events",
            Event(
                kind=PAPERS_FAILED,
                stage=CHECKPOINT,
                by=by,
                data={
                    "import_run_id": run_id,
                    "error": f"{type(exc).__name__}: {exc}",
                    "written": written,
                },
            ),
        )
        raise
    within = sum(1 for _, into in result.merged if into not in known)
    store.append(
        "events",
        Event(
            kind=PAPERS_MERGED,
            stage=CHECKPOINT,
            by=by,
            data={
                "import_run_id": run_id,
                "identified": len(records),
                "duplicates": result.duplicates,
                "within_file_duplicates": within,
                "added": len(result.added),
                "enriched": len(result.enriched),
                "merges": [list(pair) for pair in result.merged[:MAX_MERGES_LOGGED]],
            },
        ),
    )
    return ImportReport(
        run_id=run_id,
        file=name,
        records_in_file=len(records),
        added=len(result.added),
        duplicates=result.duplicates,
        within_file_duplicates=within,
        enriched=len(result.enriched),
        library_size=0,
        submitted=False,
    )
