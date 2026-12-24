"""Route group H10-4c of ``docs/port/routes.md``: queries, uploads, papers, searches, imports.

Each handler wraps the function of :mod:`literate.api.gather`;
only the declaration (path, status, how the body and query are read) is Django's.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from typing import Any, BinaryIO

from asgiref.sync import sync_to_async
from django.http import HttpRequest, StreamingHttpResponse
from ninja import NinjaAPI, Status

from literate.api import gather
from literate.api.context import ApiContext
from literate.api.gather import AbstractIn, GapDecisionIn, ImportIn, PlanEdit
from literate.api.projects import HumanAction, RunAgent

UPLOAD_READ_BYTES = 64 * 1024
"""How much of an upload's body one read takes."""


async def off_loop_chunks(chunks: Generator[bytes]) -> AsyncIterator[bytes]:
    """``chunks`` read off the event loop's thread, so a response streams them without reading
    them whole; closing this closes them (and so the file)."""

    def take() -> bytes | None:
        return next(chunks, None)

    try:
        while (chunk := await sync_to_async(take, thread_sensitive=False)()) is not None:
            yield chunk
    finally:
        chunks.close()


class InlinePdf(StreamingHttpResponse):
    """An opened upload streamed as an inline PDF, with the headers the FastAPI app sent.

    The file is closed when its chunks run out, when the server closes the stream early (a
    disconnect), and again when Django closes the response (closing twice is harmless). The body
    is an async iterator, so it is served by the ASGI server without being read into memory."""

    def __init__(self, handle: BinaryIO, filename: str) -> None:
        headers = gather.pdf_headers(handle, filename)
        self._handle = handle
        super().__init__(
            off_loop_chunks(gather.pdf_chunks(handle)),
            content_type="application/pdf",
            headers=headers,
        )

    def close(self) -> None:
        """Close the file, then the response."""
        try:
            self._handle.close()
        finally:
            super().close()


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

    @api.put("/projects/{slug}/files/{name}")
    def upload(request: HttpRequest, slug: str, name: str, by: str) -> dict[str, Any]:
        """Upload one PDF (the raw request body) and ingest it, like ``literate upload``; the
        ingest jobs are waited for under the write lock."""
        return gather.upload(ctx, slug, name, _read_upload(request), by)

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
    def get_paper_pdf(request: HttpRequest, slug: str, paper_id: str) -> InlinePdf:
        """The uploaded PDF of a paper, shown inline in the browser."""
        return InlinePdf(*gather.open_file_of_paper(ctx, slug, paper_id))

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
