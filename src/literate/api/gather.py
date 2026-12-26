"""Route group H10-4c (``docs/port/routes.md``): queries, uploads, papers, searches and imports.

The logic of these routes; the Django server (``literate_server.routes.gather``) wraps these
functions in its route declarations. Nothing here imports a web framework; errors are
the exceptions :data:`~literate.api.context.ERROR_STATUS` maps to a status.
"""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import Iterable
from datetime import date
from typing import Any, BinaryIO
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from literate.api import jobs
from literate.api.context import ApiContext, InputError, RecordNotFoundError
from literate.api.projects import HumanAction, RunAgent, start_job
from literate.core.flow import ProjectFlow
from literate.core.gaps import MAX_NOTE as MAX_GAP_NOTE
from literate.core.gaps import (
    GapDecision,
    GapError,
    decide_gap,
    gap_decisions,
    latest_analysis,
)
from literate.core.machine import ApprovalError
from literate.core.models import PaperRecord
from literate.core.paths import validate_id
from literate.core.queryplan import Concept, plan_from_yaml
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.ingest.exports import ExportFormat
from literate.ingest.imports import (
    ImportRefusedError,
    SearchDetails,
    SourceType,
    import_export,
    imported_runs,
)
from literate.ingest.upload import UploadError, upload_data
from literate.stages.gaps import check_gap_analysis
from literate.stages.search import PlanChanges, QueryChange, QueryRef, prepare_plan_edit

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
"""Largest PDF one upload request may carry."""
PDF_CHUNK_BYTES = 64 * 1024
"""How much of a PDF one chunk of the inline view carries."""
MAX_EXPORT_BYTES = 20 * 1024 * 1024
"""Largest export file one import may carry (decoded)."""
MAX_EXPORT_BASE64 = MAX_EXPORT_BYTES * 4 // 3 + 4
"""Longest ``content_base64`` an import may carry: :data:`MAX_EXPORT_BYTES`, base64-encoded."""


class AbstractIn(HumanAction):
    """Body of ``PUT /papers/{paper_id}/abstract``: the abstract the person typed in."""

    text: str = Field(max_length=20_000)


class QueryEdit(BaseModel):
    """A query as the person wrote it: in place of the query ``was`` on that database, or, with
    ``add``, a new one beside the database's others. With neither (the body from before H13-1b)
    it replaces the database's one query, or is added when the database has none."""

    database: str
    query: str
    was: str | None = None
    add: bool = False


class QueryRemoval(BaseModel):
    """A query of the plan to take out, named by its database and text."""

    database: str
    query: str


class ConceptEdit(BaseModel):
    """One concept and its keywords, as the person wants them."""

    name: str
    terms: list[str]


class PlanEdit(HumanAction):
    """Body of a query plan edit (H13-1b): the person's id, the queries they changed or added,
    the queries they removed and, when given, the whole list of concepts with their keywords."""

    queries: list[QueryEdit] = Field(default_factory=list)
    remove: list[QueryRemoval] = Field(default_factory=list)
    concepts: list[ConceptEdit] | None = None


class GapDecisionIn(HumanAction):
    """Body of a person's decision on one gap of the latest gap analysis (H13-2)."""

    version: int = Field(ge=1)
    gap: str
    decision: GapDecision
    note: str | None = Field(default=None, max_length=MAX_GAP_NOTE)


class ImportIn(BaseModel):
    """Body of an import: the file and the person's account of the search."""

    model_config = ConfigDict(extra="forbid")

    by: str
    file: str = Field(min_length=1, description="the export's file name, e.g. scopus.ris")
    content_base64: str = Field(min_length=1)
    source: str
    query: str
    searched_on: date
    platform: str | None = None
    limits: str | None = None
    filters: str | None = None
    source_type: SourceType = "database"
    format: ExportFormat | None = None
    """``None``: from the file's extension, else its content."""


def approve_queries(ctx: ApiContext, slug: str, body: HumanAction) -> dict[str, Any]:
    """``POST …/gather.search/approve-queries``: approve the latest query plan so its queries run
    (the first gather.search review)."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        version = project.approve_queries(by=body.by)
    return {
        "approved_plan": version,
        "checkpoint": project.machine.current_checkpoint,
        "status": project.machine.status,
    }


def edit_plan(ctx: ApiContext, slug: str, body: PlanEdit) -> dict[str, Any]:
    """``PUT …/gather.search/plan`` (202): put the person's queries into the plan awaiting review,
    as a background job: each query is checked again on its database (no LLM), then stored as a
    new plan version. Refusals (wrong state, unknown database, empty query, not a person) come
    before the job."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        try:
            changes = plan_changes(project, body)
            prepare_plan_edit(project, changes, body.by)
        except ApprovalError as exc:  # a non-person id is a bad input (422)
            raise InputError(str(exc)) from exc
        args = {"edit": changes.model_dump(mode="json"), "by": body.by}
        return start_job(
            ctx, project.store, "edit queries", jobs.QUERIES_EDIT, args, stage="gather.search"
        )


def plan_changes(project: ProjectFlow, body: PlanEdit) -> PlanChanges:
    """The body as :class:`~literate.stages.search.PlanChanges` (see :class:`QueryEdit` for how a
    query without ``was`` or ``add`` is read).

    Raises:
        InputError: a query with both ``was`` and ``add``; one with neither on a database that
            has several queries, or two such for one database; or a concept that breaks the
            plan's limits.
    """
    latest = project.store.read_latest("query_plan")
    planned = plan_from_yaml(latest[1]).queries if latest is not None else ()
    plain = [e.database for e in body.queries if not e.add and e.was is None]
    twice = sorted({d for d in plain if plain.count(d) > 1})
    if twice:
        raise InputError(
            f"one query per database unless marked: {', '.join(twice)} is named twice; mark a "
            "second query with add, or name the query each one replaces (was)"
        )
    changes = []
    for edit in body.queries:
        was = edit.was
        if edit.add and was is not None:
            raise InputError(f"{edit.database}: a query is either added or replaces another")
        if not edit.add and was is None:
            existing = [q.query for q in planned if q.database == edit.database]
            if len(existing) > 1:
                raise InputError(
                    f"{edit.database} has {len(existing)} queries; say which one to replace "
                    "(was), or add one (add)"
                )
            was = existing[0] if existing else None
        changes.append(QueryChange(database=edit.database, query=edit.query, was=was))
    try:
        concepts = (
            None
            if body.concepts is None
            else tuple(Concept(name=c.name, terms=tuple(c.terms)) for c in body.concepts)
        )
    except ValidationError as exc:
        problem = exc.errors()[0]
        where = ".".join(str(p) for p in problem["loc"])
        raise InputError(f"concepts: {where}: {problem['msg']}") from exc
    return PlanChanges(
        queries=tuple(changes),
        remove=tuple(QueryRef(database=r.database, query=r.query) for r in body.remove),
        concepts=concepts,
    )


def run_gaps(ctx: ApiContext, slug: str, body: RunAgent) -> dict[str, Any]:
    """``POST /gaps/run`` (202): the gap agent reads the protocol and the gathered library and
    says what the library lacks, as a job (H13-2). Refused (409) without an adopted protocol,
    before Gather, or with an empty library; nothing is written then."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        if body.max_papers is not None or body.request.strip():
            raise InputError(
                "the gap analysis takes no request: it is made without the person's view"
            )
        check_gap_analysis(project)
        ctx.runtime_for(project.store, body.runtime, body.model)  # 422 before the job
        args = jobs.choice(body.runtime, body.model)
        stage = project.machine.current_checkpoint
        return start_job(ctx, project.store, "gap analysis", jobs.GAPS_RUN, args, stage=stage)


def gaps_view(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /gaps``: the latest gap analysis, each gap with the person's decision on it, and
    whether the library has changed size since; ``analysis: null`` when none was made."""
    store = ctx.store(slug)
    try:
        latest = latest_analysis(store)
    except GapError as exc:
        return {"analysis": None, "error": str(exc)}
    if latest is None:
        return {"analysis": None}
    version, analysis = latest
    decided = gap_decisions(store, version)
    return {
        "analysis": {
            "version": version,
            "protocol_version": analysis.protocol_version,
            "library_size": analysis.library_size,
            "notes": analysis.notes,
            "gaps": [
                {
                    **gap.model_dump(mode="json"),
                    "decision": decided[gap.id].model_dump(mode="json")
                    if gap.id in decided
                    else None,
                }
                for gap in analysis.gaps
            ],
        },
        "library_now": len(store.list_papers()),
    }


def decide_gap_route(ctx: ApiContext, slug: str, body: GapDecisionIn) -> dict[str, Any]:
    """``POST /gaps/decide``: a person accepts or dismisses one gap of the latest analysis, with
    an optional note. 409 for an older version or no analysis; 422 for no such gap or a
    non-person."""
    with ctx.writing(slug):
        store = ctx.store(slug)
        try:
            decided = decide_gap(store, body.version, body.gap, body.decision, body.by, body.note)
        except ValueError as exc:  # no such gap, a note too long, not a person's id
            raise InputError(str(exc)) from exc
    return decided.model_dump(mode="json")


def upload_too_big() -> InputError:
    """The refusal of an upload over :data:`MAX_UPLOAD_BYTES`."""
    return InputError(f"the upload is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")


def check_declared_upload_size(content_length: str | None) -> None:
    """Refuse an upload whose declared ``Content-Length`` is over the cap, before anything is
    read (the shape of ``literate.api.scoping.check_declared_size``, #490)."""
    declared = content_length or ""
    if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise upload_too_big()


def collect_upload(chunks: Iterable[bytes], buffer: bytearray | None = None) -> bytes:
    """Read an upload's body from ``chunks``, stopping once the cap is passed (a 422); the shape
    of ``literate.api.scoping.collect_capped`` (#490). Never ``request.body`` on Django, which
    refuses a body over ``DATA_UPLOAD_MAX_MEMORY_SIZE``, which is smaller than the upload cap."""
    buffer = buffer if buffer is not None else bytearray()
    for chunk in chunks:
        add_upload_chunk(chunk, buffer)
    return bytes(buffer)


def add_upload_chunk(chunk: bytes, buffer: bytearray) -> None:
    """Append one chunk of an upload's body to ``buffer`` in place, refusing it (422) once the
    cap is passed; nothing is copied (the shape of ``literate.api.scoping.add_capped``, #490)."""
    buffer += chunk
    if len(buffer) > MAX_UPLOAD_BYTES:
        raise upload_too_big()


def upload(
    ctx: ApiContext,
    slug: str,
    name: str,
    data: bytes,
    by: str,
    submit: bool = True,
    batch: bool = False,
) -> dict[str, Any]:
    """``PUT …/files/{name}``: ingest one PDF (the request body, already read under the cap),
    like ``literate upload``. The ingest jobs run on their own runner, which this waits for under
    the write lock; its worker gets the server's ``after_job`` hook. ``submit=false`` leaves
    ``gather.upload`` drafting, for all but the last file of a batch, and ``batch=true`` marks that
    last file, whose submit then says the library's size (#232)."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise upload_too_big()
    if not data:
        raise InputError("the upload is empty")
    if not data.startswith(b"%PDF"):
        raise InputError(f"{name} is not a PDF")
    with ctx.writing(slug):
        project = ctx.flow(slug)
        try:
            report = upload_data(
                project,
                [(name, data)],
                by=by,
                after_job=ctx.projects.after_job,
                submit=submit,
                closes_batch=batch,
            )
        except ApprovalError as exc:  # a non-person id is a bad input here, as on every
            raise UploadError(str(exc)) from exc  # other person's route (422)
    return {
        **report.model_dump(mode="json"),
        "checkpoint": project.machine.current_checkpoint,
        "status": project.machine.status,
    }


def paper_summary(paper: PaperRecord) -> dict[str, Any]:
    """What a list of papers shows, and what the viewer can open for one."""
    return {
        "id": paper.id,
        "title": paper.title,
        "authors": paper.authors,
        "year": paper.year,
        "venue": paper.venue,
        "doi": paper.doi,
        "source": paper.source,
        "found_via": paper.found_via,
        "pages": paper.page_count,
        "has_pdf": paper.file is not None,
        "has_text": paper.text_path is not None,
        "has_abstract": bool(paper.abstract and paper.abstract.strip()),
        "text_problems": paper.text_problems,
        "ocr_pages": paper.ocr_pages,
        "url": paper.url,
        "pdf_url": paper.pdf_url,
    }


def paper_of(store: Store, paper_id: str) -> PaperRecord:
    """The paper ``paper_id``: 422 for a name that cannot be a paper, 404 when there is none."""
    validate_id(paper_id, "paper id")
    if not store.has_paper(paper_id):
        raise RecordNotFoundError(f"no paper {paper_id!r} in {store.slug}")
    return store.read_paper(paper_id)


def list_papers(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET …/papers``: every paper in the library, without abstracts."""
    store = ctx.store(slug)
    papers = [store.read_paper(paper_id) for paper_id in store.list_papers()]
    return {"papers": [paper_summary(p) for p in papers]}


def get_paper(ctx: ApiContext, slug: str, paper_id: str) -> dict[str, Any]:
    """``GET …/papers/{paper_id}``: one paper's whole record, and whether it has a PDF and page
    text to show."""
    paper = paper_of(ctx.store(slug), paper_id)
    return {**paper.model_dump(mode="json"), **paper_summary(paper)}


def set_abstract(ctx: ApiContext, slug: str, paper_id: str, body: AbstractIn) -> dict[str, Any]:
    """``PUT …/papers/{paper_id}/abstract``: put in the abstract of a paper whose record has none
    (or correct one), with the person's name recorded; returns the paper's whole record, as
    ``GET`` does."""
    validate_id(paper_id, "paper id")
    with ctx.writing(slug):
        paper = ctx.flow(slug).set_abstract(paper_id, body.text, by=body.by)
    return {**paper.model_dump(mode="json"), **paper_summary(paper)}


def open_file_of_paper(ctx: ApiContext, slug: str, paper_id: str) -> tuple[BinaryIO, str]:
    """``GET …/papers/{paper_id}/pdf``: the paper's uploaded PDF, opened (the caller closes it),
    and its file name."""
    store = ctx.store(slug)
    paper = paper_of(store, paper_id)
    if paper.file is None:
        raise RecordNotFoundError(f"{paper_id} has no uploaded PDF")
    try:
        return store.open_file(paper.file), paper.file
    except UnknownRecordError as exc:
        raise RecordNotFoundError(str(exc)) from exc


def pdf_headers(handle: BinaryIO, filename: str) -> dict[str, str]:
    """The headers of an inline PDF: its disposition and length (the handle is left at 0)."""
    size = handle.seek(0, os.SEEK_END)
    handle.seek(0)
    quoted = quote(filename)
    disposition = (
        f'inline; filename="{filename}"'
        if quoted == filename
        else f"inline; filename*=utf-8''{quoted}"
    )
    return {"Content-Disposition": disposition, "Content-Length": str(size)}


def get_paper_pages(ctx: ApiContext, slug: str, paper_id: str) -> dict[str, Any]:
    """``GET …/papers/{paper_id}/pages``: the page-numbered text extracted from a paper's PDF."""
    store = ctx.store(slug)
    paper = paper_of(store, paper_id)
    if paper.text_path is None:
        raise RecordNotFoundError(f"{paper_id} has no extracted text")
    try:
        pages = store.read_pages(paper_id)
    except UnknownRecordError as exc:  # text_path set but the text is gone
        raise RecordNotFoundError(str(exc)) from exc
    return {"paper_id": paper_id, "pages": [p.model_dump() for p in pages]}


def get_search_run(ctx: ApiContext, slug: str, run_id: str) -> dict[str, Any]:
    """``GET …/searches/{run_id}``: one search or citation lookup with the records it returned."""
    store = ctx.store(slug)
    validate_id(run_id, "search run id")
    try:
        run = store.read_search_run(run_id)
    except UnknownRecordError as exc:
        raise RecordNotFoundError(str(exc)) from exc
    return run.model_dump(mode="json")


def list_imports(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET …/imports``: the merged imports, without their records, and any whose run cannot be
    read."""
    with ctx.locked(slug):
        runs, missing = imported_runs(ctx.store(slug))
    return {
        "imports": [run.model_dump(mode="json", exclude={"records", "raw_ids"}) for run in runs],
        "missing": [{"run_id": run_id, "reason": reason} for run_id, reason in missing],
    }


def create_import(ctx: ApiContext, slug: str, body: ImportIn) -> dict[str, Any]:
    """``POST …/imports``: import one export at ``gather.upload``; 422 with the reason when
    refused."""
    if len(body.content_base64) > MAX_EXPORT_BASE64:
        raise InputError(f"the export is larger than {MAX_EXPORT_BYTES // 2**20} MB")
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InputError("content_base64 is not valid base64") from exc
    details = SearchDetails(
        source=body.source,
        query=body.query,
        searched_on=body.searched_on,
        platform=body.platform,
        limits=body.limits,
        filters=body.filters,
        source_type=body.source_type,
    )
    with ctx.writing(slug):
        flow = ctx.flow(slug)
        try:
            report = import_export(flow, body.file, data, details, body.by, body.format)
        except (ImportRefusedError, UploadError, ApprovalError) as exc:
            raise InputError(str(exc)) from exc
        return {
            **report.model_dump(mode="json"),
            "checkpoint": flow.machine.current_checkpoint,
            "status": flow.machine.status,
        }
