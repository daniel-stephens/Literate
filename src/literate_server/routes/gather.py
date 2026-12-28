"""Route group H10-4c of ``docs/port/routes.md``: queries, uploads, papers, searches, imports.

Each handler wraps the function of :mod:`literate.api.gather`;
only the declaration (path, status, how the body and query are read) is Django's.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest
from ninja import NinjaAPI, Status

from literate.api import gather, query_help
from literate.api.context import ApiContext
from literate.api.gather import AbstractIn, GapDecisionIn, ImportIn, PlanEdit
from literate.api.projects import HumanAction, RunAgent
from literate.api.query_help import DraftQueries, QueryHelpEdit
from literate_server.streaming import FileStream

UPLOAD_READ_BYTES = 64 * 1024
"""How much of an upload's body one read takes."""


def _read_upload(request: HttpRequest) -> bytes:
    """The request body, read from the stream in chunks under the cap (never ``request.body``,
    which Django refuses over ``DATA_UPLOAD_MAX_MEMORY_SIZE``, smaller than the upload cap)."""
    gather.check_declared_upload_size(request.headers.get("Content-Length"))
    return gather.collect_upload(iter(lambda: request.read(UPLOAD_READ_BYTES), b""))


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the group's routes to ``api``, over ``ctx``."""

    @api.post("/projects/{slug}/checkpoints/gather.search/approve-queries")
    def approve_queries(request: HttpRequest, slug: str, body: HumanAction) -> dict[str, Any]:
        """Approve the latest query plan so its queries run (the first gather.search review)."""
        return gather.approve_queries(ctx, slug, body)

    @api.put("/projects/{slug}/checkpoints/gather.search/plan", response={202: dict[str, Any]})
    def edit_plan(request: HttpRequest, slug: str, body: PlanEdit) -> Status[dict[str, Any]]:
        """Put the person's queries into the plan awaiting review, as a background job."""
        return Status(202, gather.edit_plan(ctx, slug, body))

    @api.get("/projects/{slug}/query-help")
    def query_help_view(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The databases query help offers and the latest plan, or null (#961)."""
        return query_help.view(ctx, slug)

    @api.put("/projects/{slug}/query-help")
    def save_query_help(request: HttpRequest, slug: str, body: QueryHelpEdit) -> dict[str, Any]:
        """Save the person's edits of the query-help plan as the next version (#961)."""
        return query_help.save(ctx, slug, body)

    @api.post("/projects/{slug}/query-help/run", response={202: dict[str, Any]})
    def run_query_help(
        request: HttpRequest, slug: str, body: DraftQueries
    ) -> Status[dict[str, Any]]:
        """Draft, or revise, the query-help plan for the picked databases, as a job (#960)."""
        return Status(202, query_help.run_job(ctx, slug, body))

    @api.put("/projects/{slug}/files/{name}")
    def upload(
        request: HttpRequest,
        slug: str,
        name: str,
        by: str,
        submit: bool = True,
        batch: bool = False,
    ) -> dict[str, Any]:
        """Upload one PDF (the raw request body) and ingest it, like ``literate upload``; the
        ingest jobs are waited for under the write lock. ``submit=false`` for all but the last
        file of a batch leaves the checkpoint drafting, so the batch is submitted once; ``batch``
        marks the batch's last file (#232)."""
        return gather.upload(ctx, slug, name, _read_upload(request), by, submit=submit, batch=batch)

    @api.get("/projects/{slug}/papers")
    def list_papers(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Every paper in the library, without abstracts (the viewer asks for one paper)."""
        return gather.list_papers(ctx, slug)

    @api.get("/projects/{slug}/papers/{paper_id}")
    def get_paper(request: HttpRequest, slug: str, paper_id: str) -> dict[str, Any]:
        """One paper's whole record, and whether it has a PDF and page text to show."""
        return gather.get_paper(ctx, slug, paper_id)

    @api.put("/projects/{slug}/papers/{paper_id}/abstract")
    def set_abstract(
        request: HttpRequest, slug: str, paper_id: str, body: AbstractIn
    ) -> dict[str, Any]:
        """Put in the abstract of a paper whose record has none (or correct one), with the
        person's name recorded; returns the paper's whole record, as ``GET`` does."""
        return gather.set_abstract(ctx, slug, paper_id, body)

    @api.get("/projects/{slug}/papers/{paper_id}/pdf")
    def get_paper_pdf(request: HttpRequest, slug: str, paper_id: str) -> FileStream:
        """The uploaded PDF of a paper, shown inline in the browser."""
        handle, filename = gather.open_file_of_paper(ctx, slug, paper_id)
        headers = gather.pdf_headers(handle, filename)
        return FileStream(handle, headers, "application/pdf", gather.PDF_CHUNK_BYTES)

    @api.get("/projects/{slug}/papers/{paper_id}/pages")
    def get_paper_pages(request: HttpRequest, slug: str, paper_id: str) -> dict[str, Any]:
        """The page-numbered text extracted from a paper's PDF."""
        return gather.get_paper_pages(ctx, slug, paper_id)

    @api.get("/projects/{slug}/searches/{run_id}")
    def get_search_run(request: HttpRequest, slug: str, run_id: str) -> dict[str, Any]:
        """One search or citation lookup with the records the database returned."""
        return gather.get_search_run(ctx, slug, run_id)

    @api.post("/projects/{slug}/gaps/run", response={202: dict[str, Any]})
    def run_gaps(request: HttpRequest, slug: str, body: RunAgent) -> Status[dict[str, Any]]:
        """The gap agent says what the gathered library lacks, as a background job (H13-2)."""
        return Status(202, gather.run_gaps(ctx, slug, body))

    @api.get("/projects/{slug}/gaps")
    def get_gaps(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The latest gap analysis with the person's decision on each gap."""
        return gather.gaps_view(ctx, slug)

    @api.post("/projects/{slug}/gaps/decide")
    def decide_gap(request: HttpRequest, slug: str, body: GapDecisionIn) -> dict[str, Any]:
        """A person accepts or dismisses one gap of the latest analysis."""
        return gather.decide_gap_route(ctx, slug, body)

    @api.get("/projects/{slug}/imports")
    def list_imports(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The merged imports, without their records, and any whose run cannot be read."""
        return gather.list_imports(ctx, slug)

    @api.post("/projects/{slug}/imports")
    def create_import(request: HttpRequest, slug: str, body: ImportIn) -> dict[str, Any]:
        """Import one export at ``gather.upload``; 422 with the reason when refused."""
        return gather.create_import(ctx, slug, body)
