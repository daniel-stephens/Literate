"""Every job the API starts, by name (H10-5, SPEC §3.10 "Jobs").

A route checks, under the project's write lock, that the job may start (and that the runtime the
person chose can be built), then starts a kind from here with JSON arguments through
:func:`literate.api.projects.start_job`. The kind opens a fresh :class:`ProjectFlow` on the job's
store and builds the runtime again from the person's choice, so it runs the same in the server's
process and in a worker process that has only the kind's name and its arguments.

Arguments every agent kind reads: ``runtime`` and ``model`` (the person's choice, ``None`` for
the review's config) and, where the route takes one, ``request``. Importing this module registers
every kind (and the upload's ``ingest``, :mod:`literate.ingest.upload`).
"""

from __future__ import annotations

from typing import Any

import literate.ingest.upload  # noqa: F401  registers the ingest kind
from literate.core.flow import ProjectFlow
from literate.core.jobs import JOB_ACTOR, JOB_FAILED, JobEnv, job_event, job_kind
from literate.core.machine import StageMachine
from literate.core.store_api import Store
from literate.stages.appraisal import run_appraisal
from literate.stages.criteria_trial import try_criteria
from literate.stages.explore import explore_scoping
from literate.stages.filter import rescreen_with_guide, run_filter
from literate.stages.fulltext import run_fulltext
from literate.stages.gaps import run_gap_analysis
from literate.stages.guide_agent import draft_guide
from literate.stages.learning import start_next_round
from literate.stages.model_check import check_model
from literate.stages.query_help import run_query_help
from literate.stages.review import run_review
from literate.stages.scoping import run_scoping
from literate.stages.search import PlanChanges, edit_query_plan, run_query_agent, run_searches
from literate.stages.snowball import run_snowball
from literate.stages.synthesis import run_synthesis
from literate.stages.synthesis_plan import run_certainty, run_plan

SCOPING_RUN = "scoping.run"
SCOPING_EXPLORE = "scoping.explore"
CRITERIA_TRIAL = "scoping.criteria_trial"
CHECKPOINT_RUN = "checkpoint.run"
SEARCHES_RUN = "gather.searches"
QUERIES_EDIT = "gather.edit_queries"
GUIDE_DRAFT = "screening.guide_draft"
GAPS_RUN = "gather.gap_analysis"
RESCREEN = "screening.rescreen"
LEARNING_ROUND = "screening.round"
MODEL_CHECK = "screening.model_check"
FULLTEXT_RUN = "fulltext.run"
APPRAISAL_RUN = "appraisal.run"
PLAN_RUN = "synthesis_plan.run"
QUERY_HELP_RUN = "gather.query_help"
CERTAINTY_RUN = "certainty.run"

DRAFTS = frozenset({SCOPING_RUN, CHECKPOINT_RUN, SEARCHES_RUN, FULLTEXT_RUN, APPRAISAL_RUN})
"""Kinds that draft their checkpoint: one cut off leaves the checkpoint ``drafting`` with no
agent at work, so :func:`record_cut_off` fails it."""
CUT_OFF = "the worker stopped before the job ended"
"""The reason a job cut off by a stopped worker is recorded with."""


def record_cut_off(
    store: Store, kind: str, job_id: str, name: str, stage: str | None, reason: str = CUT_OFF
) -> None:
    """Record a job that started and was cut off before it ended (the worker stopped).

    ``job.failed`` with ``reason`` as its error; and when the kind drafts its checkpoint and the
    project is still drafting it, the checkpoint fails with the same reason, so the person sees
    why and can start it again (never a run that looks alive, never a fake success). What the job
    wrote before it was cut off (records, costs, ``agent.run``) is kept.
    """
    store.append("events", job_event(JOB_FAILED, job_id, name, stage, error=reason))
    fail_drafting(store, kind, stage, reason)


def fail_drafting(store: Store, kind: str, stage: str | None, reason: str) -> bool:
    """Fail the checkpoint ``stage`` with ``reason`` when the job kind ``kind`` drafts it and the
    project is still drafting it (a job that ended without its stage recording how); whether it
    was failed."""
    machine = StageMachine(store)
    if (
        kind in DRAFTS
        and stage == machine.current_checkpoint
        and machine.status == "drafting"
        and not machine.is_done
    ):
        machine.fail(stage, reason, by=JOB_ACTOR)
        return True
    return False


def choice(runtime: str | None, model: str | None, **more: Any) -> dict[str, Any]:
    """The arguments of an agent kind: the person's runtime and model, and ``more``."""
    return {"runtime": runtime, "model": model, **more}


@job_kind(SCOPING_RUN)
def scoping_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Draft the scoping protocol (a run, a revision or a direction's draft).

    Args: ``request``, ``question_files`` (optional), ``runtime``, ``model``.
    """
    tracker, runtime, model = env.runtime(args)
    return run_scoping(
        ProjectFlow(env.store),
        runtime,
        tracker,
        question_files=args.get("question_files", []),
        request=args["request"],
        model=model,
    ).model_dump()


@job_kind(SCOPING_EXPLORE)
def scoping_explore(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Propose directions with pilot searches. Args: ``request``, ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return explore_scoping(
        ProjectFlow(env.store), runtime, tracker, request=args["request"], model=model
    ).model_dump()


@job_kind(CRITERIA_TRIAL)
def criteria_trial(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Try the draft's criteria on the library. Args: ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return try_criteria(ProjectFlow(env.store), runtime, tracker, model=model).model_dump(
        mode="json"
    )


@job_kind(CHECKPOINT_RUN)
def checkpoint_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Run a later checkpoint's agent. Args: ``checkpoint`` (``gather.search``,
    ``gather.snowball``, ``filter``, ``review`` or ``synthesis``), ``request``, ``max_papers``
    (filter and review), ``runtime``, ``model``."""
    checkpoint = args["checkpoint"]
    project = ProjectFlow(env.store)
    tracker, runtime, model = env.runtime(args)
    kw: dict[str, Any] = {"request": args["request"], "model": model}
    if checkpoint == "gather.search":
        return run_query_agent(project, runtime, tracker, **kw).model_dump()
    if checkpoint == "gather.snowball":
        return run_snowball(project, runtime, tracker, **kw).model_dump()
    if checkpoint == "filter":
        return run_filter(
            project, runtime, tracker, max_papers=args.get("max_papers"), **kw
        ).model_dump()
    if checkpoint == "review":
        return run_review(
            project, runtime, tracker, max_papers=args.get("max_papers"), **kw
        ).model_dump()
    if checkpoint == "synthesis":
        return run_synthesis(project, runtime, tracker, **kw).model_dump()
    raise ValueError(f"{checkpoint!r} has no agent to run")


@job_kind(SEARCHES_RUN)
def searches_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Run the approved queries on their databases (no model). No args."""
    return run_searches(ProjectFlow(env.store)).model_dump()


@job_kind(QUERIES_EDIT)
def queries_edit(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Check the person's queries on their databases and store them as the next plan version.
    Args: ``edit`` (a :class:`~literate.stages.search.PlanChanges` as JSON), ``by``; a job
    queued before H13-1b has ``queries`` (database to query) instead."""
    changes = PlanChanges.model_validate(args["edit"]) if "edit" in args else args["queries"]
    return {"plan_version": edit_query_plan(ProjectFlow(env.store), changes, args["by"])}


@job_kind(GAPS_RUN)
def gaps_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Run the gap agent on the gathered library (H13-2). Args: ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return run_gap_analysis(ProjectFlow(env.store), runtime, tracker, model=model).model_dump()


@job_kind(GUIDE_DRAFT)
def guide_draft(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Draft a screening guide. Args: ``request``, ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return draft_guide(
        ProjectFlow(env.store), runtime, tracker, request=args["request"], model=model
    ).model_dump()


@job_kind(RESCREEN)
def rescreen(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Re-screen the agent's decisions made under an older guide. Args: ``by``, ``runtime``,
    ``model``."""
    tracker, runtime, model = env.runtime(args)
    return rescreen_with_guide(
        ProjectFlow(env.store), runtime, tracker, args["by"], model=model
    ).model_dump()


@job_kind(LEARNING_ROUND)
def learning_round(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Start the next learning round. Args: ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return start_next_round(ProjectFlow(env.store), runtime, tracker, model=model).model_dump()


@job_kind(MODEL_CHECK)
def model_check(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Check a model against the person's screening decisions (H13-6b). Args: ``by``,
    ``size``, ``seed``, ``runtime``, ``model``, ``connection``, ``connection_name`` and
    ``connection_host`` (a model connection, which then wins over ``runtime`` and ``model``)."""
    tracker, runtime, model = env.runtime(args)
    return check_model(
        ProjectFlow(env.store),
        runtime,
        tracker,
        by=args["by"],
        model=model,
        size=args["size"],
        seed=args["seed"],
        connection=args.get("connection"),
        connection_name=args.get("connection_name"),
        connection_host=args.get("connection_host"),
    ).model_dump(mode="json")


@job_kind(FULLTEXT_RUN)
def fulltext_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Run the full-text agent. Args: ``request``, ``max_papers``, ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return run_fulltext(
        ProjectFlow(env.store),
        runtime,
        tracker,
        request=args["request"],
        model=model,
        max_papers=args.get("max_papers"),
    ).model_dump()


@job_kind(APPRAISAL_RUN)
def appraisal_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Run the appraisal agent. Args: ``request``, ``max_studies``, ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return run_appraisal(
        ProjectFlow(env.store),
        runtime,
        tracker,
        request=args["request"],
        model=model,
        max_studies=args.get("max_studies"),
    ).model_dump()


@job_kind(QUERY_HELP_RUN)
def query_help_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Draft or revise the query-help plan (#960). Args: ``databases``, ``request``,
    ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return run_query_help(
        ProjectFlow(env.store),
        runtime,
        tracker,
        args["databases"],
        request=args["request"],
        model=model,
    ).model_dump()


@job_kind(PLAN_RUN)
def plan_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Draft the synthesis plan. Args: ``request``, ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return dict(
        run_plan(env.store, runtime, tracker, request=args["request"], model=model).model_dump()
    )


@job_kind(CERTAINTY_RUN)
def certainty_run(env: JobEnv, args: dict[str, Any]) -> dict[str, Any]:
    """Rate the certainty of each outcome. Args: ``request``, ``runtime``, ``model``."""
    tracker, runtime, model = env.runtime(args)
    return dict(
        run_certainty(
            env.store, runtime, tracker, request=args["request"], model=model
        ).model_dump()
    )
