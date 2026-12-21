"""Full-text screening endpoints (H8-3): run the agent, decide, confirm, mark reports not
retrieved, link reports into a study, and read the state and counts.

Every write holds the project's write lock and is refused while a job runs; refusals are 409
(the checkpoint) or 422 (the input) through the app's handlers, before anything is written.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from literate.api.context import ApiContext
from literate.core.decisions import FILTER, FULLTEXT, fulltext_candidates
from literate.core.dual import hidden_verdicts, shown_agent_decisions, shown_final_decisions
from literate.core.fulltext import (
    confirm_fulltext,
    decide_fulltext,
    fulltext_counts,
    has_text,
    link_reports,
    record_retrieval,
    retrievals,
)
from literate.core.machine import TransitionError
from literate.core.studies import studies
from literate.stages.fulltext import run_fulltext


class Person(BaseModel):
    """The person acting."""

    by: str


class RunFulltext(BaseModel):
    """Body of ``POST /fulltext/run``."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None
    max_papers: int | None = Field(default=None, ge=1)


class FulltextDecision(Person):
    """Body of ``POST /fulltext/decisions``: one person's decision on one report."""

    paper: str
    decision: str
    criterion: str = "manual"
    """For ``exclude``: exactly one protocol criterion id, or ``other``."""
    reason: str
    note: str | None = None


class FulltextConfirmations(Person):
    """Body of ``POST /fulltext/confirmations``: the reports whose agent decision to confirm."""

    papers: list[str] = Field(min_length=1, max_length=1000)


class RetrievalIn(Person):
    """Body of ``POST /fulltext/retrievals``."""

    paper: str
    status: Literal["retrieved", "not_retrieved"] = "not_retrieved"
    reason: str


class StudyLink(Person):
    """Body of ``POST /fulltext/studies``: the reports of one study and its primary report."""

    reports: list[str] = Field(min_length=2, max_length=50)
    primary: str


def router(ctx: ApiContext) -> APIRouter:
    """The full-text screening routes under ``/projects/{slug}/fulltext``."""
    api = APIRouter()

    @api.get("/projects/{slug}/fulltext")
    def fulltext_state(slug: str) -> dict[str, Any]:
        """Each sought report's retrieval state, study and decisions, and the PRISMA counts.

        ``hidden`` says a report's agent verdict exists but waits for the person's blind
        decision (H8-4); the verdict itself is left out."""
        with ctx.locked(slug):
            store = ctx.store(slug)
            agent = shown_agent_decisions(store, FULLTEXT)  # no hidden verdict (H8-4)
            final = shown_final_decisions(store, FULLTEXT)
            unseen = hidden_verdicts(store, FILTER)  # being a candidate would show the verdict
            withheld = hidden_verdicts(store, FULLTEXT)  # screened, shown after the blind decision
            study = {r: s.study_id for s in studies(store).values() for r in s.report_ids}
            records = retrievals(store)
            reports = []
            listed = [p for p in fulltext_candidates(store) if p not in unseen]
            for paper in listed:
                record = records.get(paper)
                if record is not None and record.status == "not_retrieved":
                    state = "not_retrieved"
                elif (record is not None and record.status == "retrieved") or has_text(
                    store, paper
                ):
                    state = "retrieved"
                else:
                    state = "waiting"
                reports.append(
                    {
                        "paper": paper,
                        "retrieval": state,
                        "study": study.get(paper, paper),
                        "agent": agent[paper].model_dump(mode="json") if paper in agent else None,
                        "final": final[paper].model_dump(mode="json") if paper in final else None,
                        "hidden": paper in withheld,
                    }
                )
            # hidden verdicts uncounted (H8-15), at title and abstract too (#447)
            counts = fulltext_counts(store, final, listed)
        return {"reports": reports, "counts": counts.model_dump()}

    @api.post("/projects/{slug}/fulltext/run", status_code=202)
    def run_job(slug: str, body: RunFulltext) -> dict[str, Any]:
        """Start the full-text agent as a background job."""
        with ctx.writing(slug):
            project = ctx.flow(slug)
            machine = project.machine
            if machine.current_checkpoint != FULLTEXT or machine.status in (
                "awaiting_review",
                "approved",
            ):
                raise TransitionError(
                    f"cannot run {FULLTEXT}: the project is at {machine.current_checkpoint} "
                    f"({machine.status})"
                )
            tracker, runtime, model = ctx.runtime_for(project.store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                return run_fulltext(
                    project,
                    runtime,
                    tracker,
                    request=body.request,
                    model=model,
                    max_papers=body.max_papers,
                ).model_dump()

            ctx.projects.claim(slug)
            try:
                job_id = ctx.projects.runner(project.store).submit(
                    f"run {FULLTEXT}",
                    job,
                    on_finish=lambda _: ctx.projects.release(slug),
                    stage=FULLTEXT,
                )
            except BaseException:
                ctx.projects.release(slug)
                raise
        return {"job_id": job_id}

    @api.post("/projects/{slug}/fulltext/decisions")
    def decide(slug: str, body: FulltextDecision) -> dict[str, Any]:
        """Record a person's full-text decision; an exclusion names exactly one reason."""
        with ctx.writing(slug):
            record = decide_fulltext(
                ctx.store(slug),
                body.paper,
                body.decision,
                body.criterion,
                body.reason,
                body.by,
                note=body.note,
            )
        return {"recorded": record.model_dump(mode="json")}

    @api.post("/projects/{slug}/fulltext/confirmations")
    def confirm(slug: str, body: FulltextConfirmations) -> dict[str, Any]:
        """Confirm the agent's current full-text decisions as the person's."""
        with ctx.writing(slug):
            records = confirm_fulltext(ctx.store(slug), body.papers, body.by)
        return {"confirmed": [r.model_dump(mode="json") for r in records]}

    @api.post("/projects/{slug}/fulltext/retrievals")
    def retrieval(slug: str, body: RetrievalIn) -> dict[str, Any]:
        """Mark a sought report not retrieved (or retrieved after all), with a reason."""
        with ctx.writing(slug):
            record = record_retrieval(
                ctx.store(slug), body.paper, body.status, body.reason, body.by
            )
        return {"retrieval": record.model_dump(mode="json")}

    @api.post("/projects/{slug}/fulltext/studies")
    def link(slug: str, body: StudyLink) -> dict[str, Any]:
        """Link reports of one study; they count as one study, and only a report a person excluded
        is an exclusion."""
        with ctx.writing(slug):
            study = link_reports(ctx.store(slug), body.reports, body.primary, body.by)
        return {"study": study.model_dump(mode="json")}

    return api
