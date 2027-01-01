"""Full-text screening endpoints (H8-3): run the agent, decide, confirm, mark reports not
retrieved, link reports into a study, and read the state and counts.

Route group H10-4d2 of ``docs/port/routes.md``: the functions here hold the routes' logic;
``literate_server.routes.fulltext`` declares them on the Django server. Nothing at module level
imports a web framework. Every write holds the project's write lock and is refused while a
job runs; refusals are 409 (the checkpoint) or 422 (the input) through the server's handlers,
before anything is written.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from literate.api import jobs
from literate.api.context import ApiContext
from literate.api.projects import start_job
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
    unlink_reports,
)
from literate.core.machine import TransitionError
from literate.core.studies import studies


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


class StudyUnlink(Person):
    """Body of ``POST /fulltext/studies/unlink``: the reports to take out of their studies."""

    reports: list[str] = Field(min_length=1, max_length=50)


def state(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /fulltext``: each sought report's retrieval state, study and decisions, and the
    PRISMA counts.

    ``hidden`` says a report's agent verdict exists but waits for the person's blind decision
    (H8-4); the verdict itself is left out. ``study_reports`` lists every report of the report's
    study, including ones not sought at full text (#853)."""
    with ctx.locked(slug):
        store = ctx.store(slug)
        agent = shown_agent_decisions(store, FULLTEXT)  # no hidden verdict (H8-4)
        final = shown_final_decisions(store, FULLTEXT)
        unseen = hidden_verdicts(store, FILTER)  # being a candidate would show the verdict
        withheld = hidden_verdicts(store, FULLTEXT)  # screened, shown after the blind decision
        linked = studies(store)
        study = {r: s.study_id for s in linked.values() for r in s.report_ids}
        # a study keeps its id when its primary report moves to another study (#414), so the id
        # does not say which report is the primary one now
        primary = {r: s.primary_report for s in linked.values() for r in s.report_ids}
        # every report of the study, listed here or not (#853): one excluded at title and abstract
        # after it was linked is still in the study, and a link that leaves it out is refused
        members = {r: list(s.report_ids) for s in linked.values() for r in s.report_ids}
        records = retrievals(store)
        reports = []
        listed = [p for p in fulltext_candidates(store) if p not in unseen]
        for paper in listed:
            record = records.get(paper)
            if record is not None and record.status == "not_retrieved":
                retrieval = "not_retrieved"
            elif (record is not None and record.status == "retrieved") or has_text(store, paper):
                retrieval = "retrieved"
            else:
                retrieval = "waiting"
            reports.append(
                {
                    "paper": paper,
                    "retrieval": retrieval,
                    "study": study.get(paper, paper),
                    "primary_report": primary.get(paper, paper),
                    "study_reports": members.get(paper, [paper]),
                    "agent": agent[paper].model_dump(mode="json") if paper in agent else None,
                    "final": final[paper].model_dump(mode="json") if paper in final else None,
                    "hidden": paper in withheld,
                }
            )
        # hidden verdicts uncounted (H8-15), at title and abstract too (#447)
        counts = fulltext_counts(store, final, listed)
    return {"reports": reports, "counts": counts.model_dump()}


def start_run(ctx: ApiContext, slug: str, body: RunFulltext) -> dict[str, Any]:
    """``POST /fulltext/run`` (202): start the full-text agent as a background job."""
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
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="fulltext"
        )  # 422 before the job
        args = jobs.choice(
            body.runtime, body.model, request=body.request, max_papers=body.max_papers
        )
        return start_job(
            ctx, project.store, f"run {FULLTEXT}", jobs.FULLTEXT_RUN, args, stage=FULLTEXT
        )


def record_decision(ctx: ApiContext, slug: str, body: FulltextDecision) -> dict[str, Any]:
    """``POST /fulltext/decisions``: record a person's full-text decision; an exclusion names
    exactly one reason."""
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


def confirm_decisions(ctx: ApiContext, slug: str, body: FulltextConfirmations) -> dict[str, Any]:
    """``POST /fulltext/confirmations``: confirm the agent's current full-text decisions as the
    person's."""
    with ctx.writing(slug):
        records = confirm_fulltext(ctx.store(slug), body.papers, body.by)
    return {"confirmed": [r.model_dump(mode="json") for r in records]}


def mark_retrieval(ctx: ApiContext, slug: str, body: RetrievalIn) -> dict[str, Any]:
    """``POST /fulltext/retrievals``: mark a sought report not retrieved (or retrieved after
    all), with a reason."""
    with ctx.writing(slug):
        record = record_retrieval(ctx.store(slug), body.paper, body.status, body.reason, body.by)
    return {"retrieval": record.model_dump(mode="json")}


def link_study(ctx: ApiContext, slug: str, body: StudyLink) -> dict[str, Any]:
    """``POST /fulltext/studies``: link reports of one study; they count as one study, and only
    a report a person excluded is an exclusion."""
    with ctx.writing(slug):
        study = link_reports(ctx.store(slug), body.reports, body.primary, body.by)
    return {"study": study.model_dump(mode="json")}


def unlink_study(ctx: ApiContext, slug: str, body: StudyUnlink) -> dict[str, Any]:
    """``POST /fulltext/studies/unlink``: take reports out of the studies they are linked in;
    each becomes a study of its own and the others stay linked."""
    with ctx.writing(slug):
        written = unlink_reports(ctx.store(slug), body.reports, body.by)
    return {"studies": [study.model_dump(mode="json") for study in written]}
