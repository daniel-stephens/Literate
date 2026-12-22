"""Route group H10-4g of ``docs/port/routes.md``: the export, insights and report downloads, the
synthesis plan and certainty, and the reporting details.

Each handler wraps the function of :mod:`literate.api.reports`, :mod:`literate.api.synthesis_plan`
or :mod:`literate.api.reporting` that the FastAPI app's route wraps too; only the declaration
(path, status, how the body is read) is Django's.
"""

from __future__ import annotations

from typing import Any, BinaryIO

from django.http import HttpRequest, StreamingHttpResponse
from ninja import NinjaAPI, Status

from literate.api import reporting, reports, synthesis_plan
from literate.api.context import ApiContext
from literate.api.reporting import ReportingIn
from literate.api.synthesis_plan import ApprovePlan, EditPlan, OverrideCertainty, RunAgent
from literate_server.routes.gather import off_loop_chunks


class Download(StreamingHttpResponse):
    """A report file streamed as an attachment, with the FastAPI app's headers and media type.

    The body is an async iterator reading the file off the event loop, so it is never read whole;
    the file is closed when its chunks run out, at a disconnect, and when Django closes the
    response (closing twice is harmless)."""

    def __init__(self, handle: BinaryIO, headers: dict[str, str], media_type: str) -> None:
        self._handle = handle
        super().__init__(
            off_loop_chunks(reports.download_chunks(handle)),
            content_type=media_type,
            headers=headers,
        )

    def close(self) -> None:
        """Close the file, then the response."""
        try:
            self._handle.close()
        finally:
            super().close()


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add the group's routes to ``api``, over ``ctx``."""

    @api.post("/projects/{slug}/export")
    def export(request: HttpRequest, slug: str) -> dict[str, Any]:
        """Write the PRISMA counts and diagram, BibTeX and CSV tables (``literate export``)."""
        return reports.export(ctx, slug)

    @api.get("/projects/{slug}/insights")
    def project_insights(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The papers' flow and chart counts, each with the papers behind it (read-only)."""
        return reports.project_insights(ctx, slug)

    @api.get("/projects/{slug}/reports")
    def list_reports(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The export files and the latest synthesis report, each with whether it is written."""
        return reports.list_reports(ctx, slug)

    @api.get("/projects/{slug}/reports/{name}")
    def download_report(request: HttpRequest, slug: str, name: str) -> Download:
        """One export file, or ``report.md`` (the latest synthesis report), as a download."""
        return Download(*reports.open_report(ctx, slug, name))

    @api.get("/projects/{slug}/synthesis-plan")
    def view(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The latest plan, the approved plan, the latest certainty version and what blocks."""
        return synthesis_plan.view(ctx, slug)

    @api.put("/projects/{slug}/synthesis-plan")
    def edit(request: HttpRequest, slug: str, body: EditPlan) -> dict[str, Any]:
        """A person's edited plan, checked and written as the next version."""
        return synthesis_plan.edit(ctx, slug, body)

    @api.post("/projects/{slug}/synthesis-plan/run", response={202: dict[str, Any]})
    def run_plan_job(request: HttpRequest, slug: str, body: RunAgent) -> Status[dict[str, Any]]:
        """Draft the next plan version with the agent, as a background job."""
        return Status(202, synthesis_plan.run_plan_job(ctx, slug, body))

    @api.post("/projects/{slug}/synthesis-plan/approve")
    def approve(request: HttpRequest, slug: str, body: ApprovePlan) -> dict[str, Any]:
        """A person approves a plan version."""
        return synthesis_plan.approve(ctx, slug, body)

    @api.post("/projects/{slug}/certainty/run", response={202: dict[str, Any]})
    def run_certainty_job(
        request: HttpRequest, slug: str, body: RunAgent
    ) -> Status[dict[str, Any]]:
        """Rate certainty per outcome with the agent, as a background job."""
        return Status(202, synthesis_plan.run_certainty_job(ctx, slug, body))

    @api.post("/projects/{slug}/certainty/override")
    def override(request: HttpRequest, slug: str, body: OverrideCertainty) -> dict[str, Any]:
        """A person's overall level for one outcome, recorded with the reason and who."""
        return synthesis_plan.override(ctx, slug, body)

    @api.get("/projects/{slug}/reporting")
    def get_reporting(request: HttpRequest, slug: str) -> dict[str, Any]:
        """The registration, funding and competing interests on record."""
        return reporting.get_reporting(ctx, slug)

    @api.put("/projects/{slug}/reporting")
    def put_reporting(request: HttpRequest, slug: str, body: ReportingIn) -> dict[str, Any]:
        """Record the three details for the person ``by``."""
        return reporting.put_reporting(ctx, slug, body)
