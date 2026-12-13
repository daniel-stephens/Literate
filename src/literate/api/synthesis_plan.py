"""The synthesis plan and certainty endpoints (H8-6, contract C10).

- ``GET  /projects/{slug}/synthesis-plan``: the latest plan, the approved one and the latest
  certainty version, with whether the review type has a plan, the protocol's outcomes and why
  synthesis is blocked (for the Synthesis page, H8-6b).
- ``POST /projects/{slug}/synthesis-plan/run``: draft a plan with the agent (a background job).
- ``PUT  /projects/{slug}/synthesis-plan``: a person's edited plan, as the next version.
- ``POST /projects/{slug}/synthesis-plan/approve``: a person approves a plan version.
- ``POST /projects/{slug}/certainty/run``: rate certainty with the agent (a background job).
- ``POST /projects/{slug}/certainty/override``: a person's overall level for one outcome.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from literate.api.context import ApiContext
from literate.core.certainty import CertaintyError, Level
from literate.core.decisions import DecisionError, require_person
from literate.core.machine import TransitionError
from literate.core.synthesis_plan import (
    PlanError,
    SynthesisPlan,
    adopted_protocol,
    approve_plan,
    not_closed,
    plan_view,
    require_plan,
    write_plan,
)
from literate.stages.synthesis_plan import (
    CHECKPOINT,
    override_certainty,
    run_certainty,
    run_plan,
)


class RunAgent(BaseModel):
    """Body of an agent run: an optional request, runtime and model."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None


class EditPlan(BaseModel):
    """A person's plan, written as the next version."""

    by: str
    plan: dict[str, Any]


class ApprovePlan(BaseModel):
    """A person approving one plan version."""

    by: str
    version: int = Field(ge=1)


class OverrideCertainty(BaseModel):
    """A person's overall certainty for one outcome, with the reason."""

    by: str
    outcome: str
    level: Level | None
    """``None`` clears the override."""
    reason: str = Field(min_length=1, max_length=2000)


@contextmanager
def refused() -> Iterator[None]:
    """Turn a refused plan, approval or override into a 422 with the reason."""
    try:
        yield
    except (PlanError, CertaintyError, DecisionError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=" ".join(str(exc).split())[:500]) from exc


def router(ctx: ApiContext) -> APIRouter:
    """The synthesis plan and certainty routes for the app in ``ctx``."""
    api = APIRouter()

    def start(slug: str, name: str, run: Callable[..., Any], body: RunAgent) -> dict[str, Any]:
        """Check under the write lock that the run may start (a 409 if not), then queue it."""
        with ctx.writing(slug):
            store = ctx.flow(slug).store
            if not store.settings.quality_scoring:
                raise TransitionError(f"a {store.meta.review_type} review has no synthesis plan")
            adopted_protocol(store)
            not_closed(store)
            if run is run_certainty:
                require_plan(store)
            tracker, runtime, model = ctx.runtime_for(store, body.runtime, body.model)

            def job() -> dict[str, Any]:
                outcome = run(store, runtime, tracker, request=body.request, model=model)
                return dict(outcome.model_dump())

            ctx.projects.claim(slug)
            try:
                job_id = ctx.projects.runner(store).submit(
                    name, job, on_finish=lambda _: ctx.projects.release(slug), stage=CHECKPOINT
                )
            except BaseException:
                ctx.projects.release(slug)
                raise
            return {"job_id": job_id}

    @api.get("/projects/{slug}/synthesis-plan")
    def view(slug: str) -> dict[str, Any]:
        """The latest plan, the approved plan and the latest certainty version, with whether the
        review type has a plan, the adopted protocol's outcomes, and why synthesis may not be
        drafted yet (``blocked``; ``None`` when it may)."""
        with ctx.locked(slug):
            store = ctx.store(slug)
            protocol = adopted_protocol(store) if store.meta.protocol_version >= 1 else None
            blocked = None
            if protocol is not None:
                try:
                    require_plan(store)
                except TransitionError as exc:
                    blocked = str(exc)
            return {
                **plan_view(store),
                "quality_scoring": store.settings.quality_scoring,
                "outcomes": [] if protocol is None else [o.model_dump() for o in protocol.outcomes],
                "blocked": blocked,
            }

    @api.post("/projects/{slug}/synthesis-plan/run", status_code=202)
    def run_plan_job(slug: str, body: RunAgent) -> dict[str, Any]:
        """Draft the next plan version with the agent, as a background job."""
        return start(slug, "run synthesis plan", run_plan, body)

    @api.put("/projects/{slug}/synthesis-plan")
    def edit(slug: str, body: EditPlan) -> dict[str, Any]:
        """A person's edited plan, checked and written as the next version."""
        with ctx.writing(slug), refused():
            require_person(body.by)
            store = ctx.store(slug)
            version = write_plan(store, SynthesisPlan.model_validate(body.plan), by=body.by)
        return {"version": version}

    @api.post("/projects/{slug}/synthesis-plan/approve")
    def approve(slug: str, body: ApprovePlan) -> dict[str, Any]:
        """A person approves a plan version."""
        with ctx.writing(slug), refused():
            approved = approve_plan(ctx.store(slug), body.version, by=body.by)
        return {"approved": approved.model_dump(mode="json")}

    @api.post("/projects/{slug}/certainty/run", status_code=202)
    def run_certainty_job(slug: str, body: RunAgent) -> dict[str, Any]:
        """Rate certainty per outcome with the agent, as a background job."""
        return start(slug, "run certainty", run_certainty, body)

    @api.post("/projects/{slug}/certainty/override")
    def override(slug: str, body: OverrideCertainty) -> dict[str, Any]:
        """A person's overall level for one outcome, recorded with the reason and who."""
        with ctx.writing(slug), refused():
            version = override_certainty(
                ctx.store(slug), body.outcome, body.level, body.reason, by=body.by
            )
        return {"version": version}

    return api
