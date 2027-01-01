"""Route group H10-4d1 (``docs/port/routes.md``): title and abstract screening.

Decisions and confirmations, the screening guide and its versions, the blind check, overturns
and re-screening, learning rounds and screening notes. The logic of these routes; the Django
server (``literate_server.routes.screening``) wraps these functions in its route declarations.
Nothing here imports a web framework; errors are the exceptions
:data:`~literate.api.context.ERROR_STATUS` maps to a status. Writes hold the project's write lock
(``ctx.writing``), and the job routes start their job under it (202 with the job id).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from literate.api import jobs
from literate.api.context import ApiContext, InputError, RecordNotFoundError, refuse_nul
from literate.api.projects import HumanAction, RunAgent, start_job
from literate.core.decisions import DecisionError
from literate.core.guide import (
    GuideNotFoundError,
    add_screening_note,
    adopt_guide,
    adopted_guide,
    guide_to_yaml,
    read_guide,
    screening_notes,
    write_guide,
)
from literate.core.holdout import MAX_REASON as MAX_CHECK_REASON
from literate.core.holdout import accept_check
from literate.core.miss_rate import DEFAULT_SAMPLE, MAX_SAMPLE, start_check
from literate.core.model_check import (
    DEFAULT_SIZE,
    MAX_SIZE,
    MIN_DECIDED,
    ModelCheckError,
    model_checks,
)
from literate.core.overturns import (
    OVERTURN_BATCH,
    overturns,
    overturns_since_guide,
    stale_decisions,
)
from literate.core.review_config import load_config
from literate.stages.filter import check_rescreen
from literate.stages.guide_agent import check_draft
from literate.stages.learning import check_round, rounds_view
from literate.stages.model_check import check_ready


class CheckAcceptance(HumanAction):
    """Body of going ahead after a failed blind check: the person's reason (H3-6)."""

    reason: str = Field(max_length=MAX_CHECK_REASON)


class MissRateStart(HumanAction):
    """Body of starting a miss-rate check: how many of the agent's excludes to sample (H13-9)."""

    size: int = Field(default=DEFAULT_SAMPLE, ge=1, le=MAX_SAMPLE)


class ModelCheckIn(HumanAction):
    """Body of a model check (H13-6b): the model to check, as a runtime and model or one of the
    caller's own model connections, and the sample's size and seed."""

    runtime: str | None = None
    model: str | None = Field(default=None, max_length=100)
    connection: int | None = Field(default=None, ge=1)
    size: int = Field(default=DEFAULT_SIZE, ge=MIN_DECIDED, le=MAX_SIZE)
    seed: int = Field(default=0, ge=0)


class DecisionRow(BaseModel):
    """One screening decision by a person."""

    paper: str
    decision: str
    criterion: str = "manual"
    reason: str
    note: str | None = None
    """The person's own thinking on the paper (H3-4a)."""


class Decisions(HumanAction):
    """Body of ``POST /decisions``: like ``literate decide`` (one row or many)."""

    rows: list[DecisionRow] = Field(min_length=1, max_length=1000)


class GuideRuleIn(BaseModel):
    """One rule of a screening guide a person writes."""

    criterion: str
    text: str
    from_papers: list[str] = Field(default_factory=list, max_length=100)


class GuideIn(HumanAction):
    """Body of ``PUT /screening/guide``: the rules of a guide the person writes and adopts."""

    rules: list[GuideRuleIn] = Field(max_length=100)


class GuideAdoption(HumanAction):
    """Body of ``POST /screening/guide/adopt``: the version a person adopts."""

    version: int = Field(ge=1)


class ScreeningNoteIn(HumanAction):
    """Body of ``POST /screening/notes``: a person's note on the screening as a whole."""

    text: str = Field(max_length=10_000)  # the core's 2000 applies after whitespace collapses


class Confirmations(HumanAction):
    """Body of ``POST /confirmations``: like ``literate confirm``; no papers means all."""

    papers: list[str] | None = Field(default=None, max_length=1000)
    only: str | None = None


def decide(ctx: ApiContext, slug: str, body: Decisions) -> dict[str, Any]:
    """``POST /decisions``: record a person's screening decisions, like ``literate decide``."""
    rows = [(r.paper, r.decision, r.criterion, r.reason) for r in body.rows]
    notes = [r.note for r in body.rows]
    with ctx.writing(slug):
        decisions = ctx.flow(slug).decide(rows, by=body.by, notes=notes)
    return {"recorded": [d.model_dump(mode="json") for d in decisions]}


def confirm(ctx: ApiContext, slug: str, body: Confirmations) -> dict[str, Any]:
    """``POST /confirmations``: confirm the agent's current decisions as the person's, like
    ``literate confirm``."""
    with ctx.writing(slug):
        records, skipped = ctx.flow(slug).confirm(body.papers, by=body.by, only=body.only)
    return {"confirmed": [d.model_dump(mode="json") for d in records], "skipped": skipped}


def screening_guide(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /screening/guide``: the adopted guide (``None`` for none) and every version."""
    store = ctx.store(slug)
    current = adopted_guide(store)
    return {
        "adopted": (
            {"version": current.version, **current.guide.model_dump(mode="json")}
            if current
            else None
        ),
        "versions": store.list_versions("guide"),
    }


def screening_guide_version(ctx: ApiContext, slug: str, version: int) -> dict[str, Any]:
    """``GET /screening/guide/{version}``: one guide version and its YAML (404 for none)."""
    store = ctx.store(slug)
    try:
        guide = read_guide(store, version)
    except GuideNotFoundError as exc:
        raise RecordNotFoundError(str(exc)) from exc
    return {"version": version, **guide.model_dump(mode="json"), "yaml": guide_to_yaml(guide)}


def draft_screening_guide(ctx: ApiContext, slug: str, body: RunAgent) -> dict[str, Any]:
    """``POST /screening/guide/draft`` (202): the guide agent drafts a guide from the person's
    screening, as a job (H3-4b).

    The draft is the next version, not adopted. Refused (409) away from ``filter``, without an
    adopted protocol, or before any person's decision; nothing is written then.
    """
    with ctx.writing(slug):
        project = ctx.flow(slug)
        if body.max_papers is not None:
            raise InputError("max_papers is for filter and review only")
        check_draft(project)
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="screening"
        )  # 422 before the job
        args = jobs.choice(body.runtime, body.model, request=body.request)
        name = "draft the screening guide"
        return start_job(ctx, project.store, name, jobs.GUIDE_DRAFT, args, stage="filter")


def put_screening_guide(ctx: ApiContext, slug: str, body: GuideIn) -> dict[str, Any]:
    """``PUT /screening/guide``: a person writes a guide; it is the next version, adopted."""
    with ctx.writing(slug):
        store = ctx.store(slug)
        version = write_guide(store, [r.model_dump() for r in body.rules], by=body.by)
        guide = read_guide(store, version)
    return {"version": version, **guide.model_dump(mode="json")}


def adopt_screening_guide(ctx: ApiContext, slug: str, body: GuideAdoption) -> dict[str, Any]:
    """``POST /screening/guide/adopt``: a person adopts an existing version (404 for none)."""
    with ctx.writing(slug):
        store = ctx.store(slug)
        try:
            guide = adopt_guide(store, body.version, by=body.by)
        except GuideNotFoundError as exc:
            raise RecordNotFoundError(str(exc)) from exc
    return {"version": body.version, **guide.model_dump(mode="json")}


def accept_blind_check(ctx: ApiContext, slug: str, body: CheckAcceptance) -> dict[str, Any]:
    """``POST /screening/check/accept``: a person goes ahead after a failed blind check, with a
    reason the checklist reports. 409 without a failed check; 422 for a blank or overlong
    reason."""
    with ctx.writing(slug):
        store = ctx.store(slug)
        try:
            check = accept_check(store, body.reason, by=body.by)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
    return check.model_dump(mode="json")


def start_miss_rate(ctx: ApiContext, slug: str, body: MissRateStart) -> dict[str, Any]:
    """``POST /screening/miss-rate``: a person starts a miss-rate check: a seeded random sample
    of the papers the agent excluded and no person decided, to screen with ordinary decisions
    (H13-9). 409 when there is nothing to sample or a check is still open; 422 when ``by`` is
    not a person."""
    with ctx.writing(slug):
        store = ctx.store(slug)
        try:
            check = start_check(store, body.by, body.size)
        except ValueError as exc:  # not a person's id, or a size out of range
            raise InputError(str(exc)) from exc
    return check.view()


def screening_overturns(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /screening/overturns``: the person's overturns of the agent, how many a new guide
    draft has not seen, and how many agent decisions a re-screen with the adopted guide would
    change (H3-7)."""
    store = ctx.store(slug)
    return {
        "overturns": [o.model_dump(mode="json") for o in overturns(store)],
        "since_guide": len(overturns_since_guide(store)),
        "batch": OVERTURN_BATCH,
        "stale": len(stale_decisions(store)),
    }


def rescreen_job(ctx: ApiContext, slug: str, body: HumanAction) -> dict[str, Any]:
    """``POST /screening/rescreen`` (202): re-screen the agent's own decisions made under an older
    guide, as a job (H3-7). Refused (409/422) before anything is written, as ``check_rescreen``."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        try:
            check_rescreen(project, body.by)
        except DecisionError as exc:
            raise InputError(str(exc)) from exc
        ctx.runtime_for(project.store, None, None, task="screening")  # 422 before the job
        args = jobs.choice(None, None, by=body.by)
        name = "re-screen with the guide"
        return start_job(ctx, project.store, name, jobs.RESCREEN, args, stage="filter")


def screening_rounds(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /screening/rounds``: the learning rounds, the sample, whether the next can start,
    and the disagreements on labelled papers; never a pool verdict on an unlabelled paper
    (H3-5b, rule 5)."""
    return rounds_view(ctx.flow(slug)).model_dump(mode="json")


def start_screening_round(ctx: ApiContext, slug: str, body: RunAgent) -> dict[str, Any]:
    """``POST /screening/rounds`` (202): start the next learning round as a job: the agent tries
    a pool, the least sure are chosen. Refused (409) before anything is written, as
    ``check_round``."""
    with ctx.writing(slug):
        project = ctx.flow(slug)
        if body.max_papers is not None or body.request:
            raise InputError("a learning round takes only runtime and model")
        check_round(project)
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="screening"
        )  # 422 before the job
        args = jobs.choice(body.runtime, body.model)
        name = "start a learning round"
        return start_job(ctx, project.store, name, jobs.LEARNING_ROUND, args, stage="filter")


def model_check_job(ctx: ApiContext, slug: str, body: ModelCheckIn) -> dict[str, Any]:
    """``POST /screening/model-check`` (202): check a model against the person's title/abstract
    decisions, as a job (H13-6b). Refused (422) before anything is written: too few decided
    papers, a connection named with a runtime or model, or a model that cannot start. That a
    connection is the caller's own is the server's check (``literate_server.routes``)."""
    if body.connection is not None and (body.runtime or body.model):
        raise InputError("name a model connection, or a runtime and model, not both")
    refuse_nul(body)
    with ctx.writing(slug):
        project = ctx.flow(slug)
        try:
            check_ready(project, body.size, body.seed)
        except ModelCheckError as exc:
            raise InputError(str(exc)) from exc
        ctx.runtime_for(  # 422 first
            project.store, body.runtime, body.model, body.connection, task="screening"
        )
        used = body.connection
        if used is None and not (body.runtime or body.model):
            # screening's own connection, else the review's, as the filter runs on (#1059 R1-1)
            config = load_config(project.store)
            used = config.tasks.get("screening") or config.connection
        name: str | None = None
        host: str | None = None
        if used is not None and ctx.connection_for is not None:
            try:
                found = ctx.connection_for(project.store, used, False)
            except ValueError as exc:
                raise InputError(str(exc)) from exc
            name, host = found.name, found.host
        args = jobs.choice(
            body.runtime,
            body.model,
            by=body.by,
            size=body.size,
            seed=body.seed,
            connection=used,
            connection_name=name,
            connection_host=host,
        )
        return start_job(
            ctx, project.store, "check a model", jobs.MODEL_CHECK, args, stage="filter"
        )


def model_check_results(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /screening/model-check``: the latest model checks, newest first (H13-6b)."""
    checks = model_checks(ctx.store(slug))
    return {"checks": [c.model_dump(mode="json") for c in checks]}


def get_screening_notes(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET /screening/notes``: the people's general screening notes, oldest first."""
    notes = screening_notes(ctx.store(slug))
    return {"notes": [n.model_dump(mode="json") for n in notes]}


def post_screening_note(ctx: ApiContext, slug: str, body: ScreeningNoteIn) -> dict[str, Any]:
    """``POST /screening/notes``: a person adds a note on the screening as a whole."""
    with ctx.writing(slug):
        note = add_screening_note(ctx.store(slug), body.text, by=body.by)
    return {"note": note.model_dump(mode="json")}
