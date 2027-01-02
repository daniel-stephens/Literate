"""The appraisal checkpoint's endpoints (H8-5, contract C10).

- ``GET  /projects/{slug}/appraisal``: the tool and each included study with its design, its
  current judgements (a person's or the agent's draft), failed quotes and unquoted answers first,
  and ``needs_person``: the items the agent did not judge validly, each with the reason. An
  agent's draft and a ``needs_person`` item carry ``earlier``: a person's judgement of that item
  from before the study was appraised again, or ``None`` (#816).
- ``POST /projects/{slug}/appraisal/run``: run the appraisal agent as a background job.
- ``POST /projects/{slug}/appraisal/confirm``: a person confirms one judgement as it is.
- ``POST /projects/{slug}/appraisal/confirm-study``: confirm every judgement of a study, except
  ones whose quote was not found, which a person opens one by one.
- ``POST /projects/{slug}/appraisal/override``: a person's own judgement, with a reason; also
  how a person judges an item listed in ``needs_person``.
- ``POST /projects/{slug}/appraisal/design``: a person corrects a study's design, with a reason.

Route group H10-4f of ``docs/port/routes.md``: the functions here hold the routes' logic;
``literate_server.routes.appraisal`` declares them on the Django server. Nothing at module level
imports a web framework: a refused judgement is an
:class:`~literate.api.context.InputError` (422) through the server's handlers. Every write holds
the project's write lock (``ctx.writing``) and is refused while a job runs; the view takes the
lock without refusing (``ctx.locked``). A body holding a NUL character is refused (422) before
the lock is taken, and so before the agent's paid run: Postgres cannot store it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel, Field

from literate.api import jobs
from literate.api.context import ApiContext, InputError, refuse_nul
from literate.api.projects import start_job
from literate.core.appraisal import (
    AppraisalError,
    confirm,
    confirm_study,
    correct_design,
    current,
    earlier,
    included_studies,
    is_final,
    needs_person,
    override,
    project_tool,
)
from literate.core.appraisal_tools import AppraisalToolError
from literate.core.decisions import DecisionError, is_person
from literate.core.machine import TransitionError
from literate.core.models import Appraisal
from literate.stages.appraisal import CHECKPOINT


class RunAppraisal(BaseModel):
    """Body of a run: an optional request to the agent, runtime, model and study cap."""

    request: str = Field(default="", max_length=4000)
    runtime: str | None = None
    model: str | None = None
    max_studies: int | None = Field(default=None, ge=1)


class ConfirmItem(BaseModel):
    """A person confirming one judgement."""

    by: str
    study: str
    item: str


class ConfirmStudy(BaseModel):
    """A person confirming every judgement of a study."""

    by: str
    study: str


class OverrideItem(ConfirmItem):
    """A person's own judgement: an answer of the tool, a reason, and a quote when it needs one."""

    judgement: str
    reason: str = Field(min_length=1, max_length=2000)
    quote: str | None = None
    paper: str | None = None
    page: int | None = Field(default=None, ge=1)


class CorrectDesign(BaseModel):
    """A person's correction of a study's design, with the reason."""

    by: str
    study: str
    design: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)


@contextmanager
def refused() -> Iterator[None]:
    """Turn a refused judgement into an :class:`InputError` (422) with the reason."""
    try:
        yield
    except (AppraisalError, AppraisalToolError, DecisionError) as exc:
        raise InputError(str(exc)) from exc


def _order(record: Appraisal, place: dict[str, int]) -> tuple[int, int]:
    """Failed quotes first, then answers without a quote, then the rest, each in tool order."""
    if record.quote_check in ("not_found", "wrong_page"):
        rank = 0
    else:
        rank = 1 if record.quote is None else 2
    return rank, place.get(record.item_id, len(place))


def _earlier(record: Appraisal | None) -> dict[str, Any] | None:
    """A person's judgement from before the study's newest agent run, as the page shows it
    (:func:`~literate.core.appraisal.earlier`); ``confirmed`` says it agreed with the agent's
    draft of that time instead of overriding it."""
    if record is None:
        return None
    return {
        "judgement": record.judgement,
        "reason": record.reason,
        "quote": record.quote,
        "paper_id": record.paper_id,  # the report the quote and page are of
        "page": record.page,
        "quote_check": record.quote_check,
        "by": record.by,
        "at": record.time.isoformat(),
        "confirmed": record.confirms is not None,
    }


def view(ctx: ApiContext, slug: str) -> dict[str, Any]:
    """``GET …/appraisal``: the tool and every included study with its design and current
    judgements."""
    with ctx.locked(slug), refused():
        store = ctx.store(slug)
        tool = project_tool(store)
        now = current(store, tool)
        left = needs_person(store, tool)
        before = earlier(store, tool)
        place = {c.id: n for n, c in enumerate(tool.all_items())}
        rows = []
        for study in included_studies(store):
            items = sorted(now.get(study.study_id, {}).values(), key=lambda r: _order(r, place))
            old = before.get(study.study_id, {})
            rows.append(
                {
                    **study.model_dump(mode="json"),
                    "judgements": [
                        {
                            **r.model_dump(mode="json"),
                            # beside the agent's new draft only: a person's own current
                            # judgement lost nothing
                            "earlier": None if is_person(r.by) else _earlier(old.get(r.item_id)),
                        }
                        for r in items
                    ],
                    "confirmed": sum(is_final(r) for r in items),
                    "needs_person": [
                        {
                            "item_id": g.item_id,
                            "category": g.category,
                            "reason": g.reason,
                            "earlier": _earlier(old.get(g.item_id)),
                        }
                        for g in left.get(study.study_id, [])
                    ],
                }
            )
        return {"tool": tool.model_dump(mode="json"), "studies": rows}


def start_run(ctx: ApiContext, slug: str, body: RunAppraisal) -> dict[str, Any]:
    """``POST …/appraisal/run`` (202): start the appraisal agent as a background job, checked
    under the write lock."""
    refuse_nul(body)
    with ctx.writing(slug):
        project = ctx.flow(slug)
        machine = project.machine
        if machine.current_checkpoint != CHECKPOINT or machine.status in (
            "awaiting_review",
            "approved",
        ):
            raise TransitionError(
                f"cannot run appraisal: the project is at {machine.current_checkpoint} "
                f"({machine.status})"
            )
        with refused():
            project_tool(project.store)
        ctx.runtime_for(
            project.store, body.runtime, body.model, task="appraisal"
        )  # 422 before the job
        args = jobs.choice(
            body.runtime, body.model, request=body.request, max_studies=body.max_studies
        )
        return start_job(
            ctx, project.store, "run appraisal", jobs.APPRAISAL_RUN, args, stage=CHECKPOINT
        )


def confirm_judgement(ctx: ApiContext, slug: str, body: ConfirmItem) -> dict[str, Any]:
    """``POST …/appraisal/confirm``: a person confirms the agent's current judgement of one
    item."""
    refuse_nul(body)
    with ctx.writing(slug), refused():
        record = confirm(ctx.store(slug), body.study, body.item, by=body.by)
    return {"recorded": record.model_dump(mode="json")}


def confirm_whole_study(ctx: ApiContext, slug: str, body: ConfirmStudy) -> dict[str, Any]:
    """``POST …/appraisal/confirm-study``: a person confirms every judgement of a study;
    not-found quotes are left for them."""
    refuse_nul(body)
    with ctx.writing(slug), refused():
        records, skipped = confirm_study(ctx.store(slug), body.study, by=body.by)
    return {"recorded": [r.model_dump(mode="json") for r in records], "skipped": skipped}


def override_judgement(ctx: ApiContext, slug: str, body: OverrideItem) -> dict[str, Any]:
    """``POST …/appraisal/override``: a person's own judgement of one item, with a reason (and
    its quote, checked)."""
    refuse_nul(body)
    with ctx.writing(slug), refused():
        record = override(
            ctx.store(slug),
            body.study,
            body.item,
            judgement=body.judgement,
            reason=body.reason,
            by=body.by,
            quote=body.quote,
            paper_id=body.paper,
            page=body.page,
        )
    return {"recorded": record.model_dump(mode="json")}


def correct_study_design(ctx: ApiContext, slug: str, body: CorrectDesign) -> dict[str, Any]:
    """``POST …/appraisal/design``: a person corrects an included study's design, with a
    reason."""
    refuse_nul(body)
    with ctx.writing(slug), refused():
        study = correct_design(
            ctx.store(slug), body.study, design=body.design, reason=body.reason, by=body.by
        )
    return {"recorded": study.model_dump(mode="json")}
