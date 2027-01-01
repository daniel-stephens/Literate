"""The tasks a person can give their own model connection (#1045, #1057).

A review has one model connection, which every agent uses. A task may name another: screening on
a cheap model, synthesis on a strong one. The seven tasks are what a person sees. Each covers
several runs, as :data:`JOB_TASKS` and :data:`RUN_TASKS` list them. The owner confirmed the groups
on 2027-01-01. Query help counts as scoping and gap analysis as synthesis, because neither has a
group of its own.
"""

from __future__ import annotations

from typing import Any, Final, Literal

Task = Literal["scoping", "screening", "fulltext", "extraction", "appraisal", "synthesis", "chat"]

TASKS: Final[dict[Task, str]] = {
    "scoping": "Scoping and search queries",
    "screening": "Screening",
    "fulltext": "Full-text screening",
    "extraction": "Extraction",
    "appraisal": "Appraisal",
    "synthesis": "Synthesis and report",
    "chat": "Chat",
}
"""Each task and the name a person sees, in the order of the review."""

JOB_TASKS: Final[dict[str, Task]] = {
    "scoping.run": "scoping",
    "scoping.explore": "scoping",
    "scoping.criteria_trial": "scoping",
    "gather.query_help": "scoping",
    "screening.guide_draft": "screening",
    "screening.rescreen": "screening",
    "screening.round": "screening",
    "screening.model_check": "screening",
    "fulltext.run": "fulltext",
    "appraisal.run": "appraisal",
    "synthesis_plan.run": "synthesis",
    "certainty.run": "synthesis",
    "gather.gap_analysis": "synthesis",
}
"""The task of each agent job kind; ``checkpoint.run`` goes by :data:`CHECKPOINTS`."""

CHECKPOINTS: Final[dict[str, Task]] = {
    "filter": "screening",
    "review": "extraction",
    "synthesis": "synthesis",
}
"""The task of a ``checkpoint.run`` job, by its ``checkpoint`` argument."""

RUN_TASKS: Final[dict[str, Task]] = {
    "scoping": "scoping",
    "scoping.explore": "scoping",
    "scoping.criteria_trial": "scoping",
    "screening.guide_draft": "screening",
    "filter": "screening",
    "screening.rescreen": "screening",
    "screening.round": "screening",
    "screening.model_check": "screening",
    "filter.fulltext": "fulltext",
    "review": "extraction",
    "appraisal": "appraisal",
    "synthesis_plan": "synthesis",
    "certainty": "synthesis",
    "synthesis": "synthesis",
}
"""The task of each run the cost estimate prices (:data:`literate.core.cost_estimate.RUNS`)."""


def task_of_job(kind: str, args: dict[str, Any]) -> Task | None:
    """The task a job of ``kind`` with ``args`` belongs to; ``None`` for a job with no agent."""
    if kind == "checkpoint.run":
        return CHECKPOINTS.get(str(args.get("checkpoint")))
    return JOB_TASKS.get(kind)


def task_of_run(run: str) -> Task | None:
    """The task of a run the cost estimate prices; ``None`` for one no task covers."""
    return RUN_TASKS.get(run)
